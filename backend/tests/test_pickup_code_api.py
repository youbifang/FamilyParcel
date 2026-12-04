"""手动取件码接口鉴权与落库回归。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="fp-pickup-api-import-")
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


class PickupCodeApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fp-pickup-api-")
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
        main.HUB.auth.create_group("home", "我的家")
        for uid in ("alice", "bob"):
            main.HUB.auth.create_user(uid, uid, "StrongPass1!", "user", "home")
        main.HUB.report({
            "device": "alice",
            "packages": [{"platform": "jd", "order_id": "JD-API-1", "status": "arrived"}],
        })

    def tearDown(self):
        main.HUB, main.CFG = self._old_hub, self._old_cfg
        self.env.stop()
        self.tmp.cleanup()

    def _login(self, uid: str):
        self.assertEqual(self.client.post(
            "/api/v1/login", json={"id": uid, "password": "StrongPass1!"}
        ).status_code, 200)

    def test_owner_can_set_and_others_cannot(self):
        key = "jd:JD-API-1"
        self.assertEqual(self.client.post(
            "/api/v1/packages/pickup-code", json={"key": key, "pickup_code": "8-1-205"}
        ).status_code, 401)
        self._login("bob")
        self.assertEqual(self.client.post(
            "/api/v1/packages/pickup-code", json={"key": key, "pickup_code": "8-1-205"}
        ).status_code, 400)
        self._login("alice")
        resp = self.client.post(
            "/api/v1/packages/pickup-code", json={"key": key, "pickup_code": "8-1-205"})
        self.assertEqual(resp.status_code, 200)
        items = self.client.get("/api/v1/all").json()["items"]
        item = next(i for i in items if i["hub_key"] == key)
        self.assertEqual(item["pickup_code"], "8-1-205")
        self.assertEqual(item["pickup_code_source"], "manual")


if __name__ == "__main__":
    unittest.main()
