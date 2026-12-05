"""安全回归：滑块答案不泄露、验证接口限流、安全响应头与敏感信息脱敏。"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="fp-security-import-")
for _sub in ("data", "dump"):
    (Path(_TMP) / _sub).mkdir(parents=True, exist_ok=True)
os.environ.update({
    "HUB_DB": str(Path(_TMP) / "data/hub.sqlite"),
    "HUB_CONFIG": str(BACKEND.parent / "config.hub.example.json"),
    "HUB_LOG": str(Path(_TMP) / "dump/hub.log"),
    "HUB_DEFER": str(Path(_TMP) / "dump/deferred.json"),
    "FP_PORT_FILE": str(Path(_TMP) / "data/server.port"),
    "FP_RUNNING_PORT": "8793",
    "FP_PORT_AUTO_RESTART": "0",
    "FP_FRONTEND_DIST": str(BACKEND.parent / "frontend/dist"),
    "FP_ADMIN_DIST": str(BACKEND.parent / "admin-frontend/dist"),
})

from app import core, main  # noqa: E402


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fp-security-")
        root = Path(self.tmp.name)
        for sub in ("data", "dump"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        self.env = patch.dict(os.environ, {
            "HUB_DB": str(root / "data/hub.sqlite"),
            "HUB_CONFIG": str(BACKEND.parent / "config.hub.example.json"),
            "HUB_LOG": str(root / "dump/hub.log"),
            "HUB_DEFER": str(root / "dump/deferred.json"),
            "FP_PORT_FILE": str(root / "data/server.port"),
            "FP_RUNNING_PORT": "8793",
            "FP_PORT_AUTO_RESTART": "0",
            "FP_FRONTEND_DIST": str(BACKEND.parent / "frontend/dist"),
            "FP_ADMIN_DIST": str(BACKEND.parent / "admin-frontend/dist"),
        })
        self.env.start()
        self._old_hub, self._old_cfg = main.HUB, main.CFG
        main.HUB = core.Hub(str(root / "data/hub.sqlite"),
                            core.load_config(str(BACKEND.parent / "config.hub.example.json")))
        main.CFG = main.HUB.cfg
        self.client = TestClient(main.app)

    def tearDown(self):
        main.HUB, main.CFG = self._old_hub, self._old_cfg
        self.env.stop()
        self.tmp.cleanup()

    def test_slide_images_are_png_without_answer_in_source(self):
        bg, piece = main._slide_images(123, 80)
        self.assertTrue(bg.startswith("data:image/png;base64,"))
        self.assertTrue(piece.startswith("data:image/png;base64,"))
        for url in (bg, piece):
            raw = base64.b64decode(url.split(",", 1)[1]).decode("utf-8", "replace")
            self.assertNotIn("<svg", raw)
            self.assertNotIn("translate(", raw)

    def test_slide_correct_answer_passes(self):
        cid, data = main._new_challenge("slide")
        trail = [[0, 80], [10, 80], [20, 80], [30, 80], [40, 80]]
        self.assertTrue(main._verify_slide(cid, data["answer"], 500, trail))

    def test_slide_tries_limited(self):
        cid, data = main._new_challenge("slide")
        trail = [[0, 80], [10, 80], [20, 80], [30, 80], [40, 80]]
        for _ in range(3):
            self.assertFalse(main._verify_slide(cid, 0, 500, trail))
        # 第 4 次即使用正确答案也应被作废
        self.assertFalse(main._verify_slide(cid, data["answer"], 500, trail))

    def test_verify_endpoint_throttled(self):
        main._VERIFY_HITS.clear()
        for _ in range(main.VERIFY_MAX):
            self.assertFalse(main.verify_throttled("1.2.3.4"))
        self.assertTrue(main.verify_throttled("1.2.3.4"))
        main._VERIFY_HITS.clear()

    def test_security_headers_present(self):
        r = self.client.get("/health")
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        # 飞牛桌面/应用中心通过 iframe 嵌入，不能下发 X-Frame-Options: DENY
        self.assertIsNone(r.headers.get("x-frame-options"))
        self.assertIn("content-security-policy", r.headers)
        self.assertIn("frame-ancestors *", r.headers["content-security-policy"])
        self.assertIn("referrer-policy", r.headers)

    def test_health_hides_database_url(self):
        data = self.client.get("/health").json()
        self.assertNotIn("url", data.get("database", {}))

    def test_anonymous_me_hides_group_details(self):
        data = self.client.get("/api/v1/me").json()
        for group in data.get("groups", []):
            self.assertEqual(set(group.keys()), {"id", "name"})

    def test_must_change_blocks_business_endpoints(self):
        main.HUB.auth.set_setting("allow_self_edit_password", "1")
        main.HUB.auth.create_user("newbie", "新手", "StrongPass1!", "user", "")
        main.HUB.auth.set_password("newbie", "StrongPass1!", must_change=True)
        token, _ = main.HUB.auth.login("newbie", "StrongPass1!")
        c = TestClient(main.app, cookies={main.COOKIE_NAME: token})
        self.assertEqual(c.get("/api/v1/list").status_code, 403)
        self.assertEqual(c.get("/api/v1/me").status_code, 200)
        r = c.post("/api/v1/me/password", json={
            "old": "StrongPass1!", "new": "EvenStronger2!"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c.get("/api/v1/list").status_code, 200)

    def test_cors_rejects_scheme_mismatch(self):
        r = self.client.options("/api/v1/me", headers={
            "origin": "http://fa.example.com",
            "host": "fa.example.com",
            "x-forwarded-proto": "https",
            "access-control-request-method": "GET",
        })
        self.assertNotIn("access-control-allow-origin", r.headers)

    def test_api_docs_disabled_by_default(self):
        self.assertEqual(self.client.get("/docs").status_code, 404)
        self.assertEqual(self.client.get("/openapi.json").status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
