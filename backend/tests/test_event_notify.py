"""事件通知：同一事件同一用户只推一次，覆盖新到件、手工录入和入群流程。"""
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

_TMP = tempfile.mkdtemp(prefix="fp-event-notify-import-")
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

from app import core, main, notify  # noqa: E402


class EventNotifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fp-event-notify-")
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
        # 每个用例用全新 HUB，避免同组重复入群 / 重复申请导致顺序依赖。
        self._old_hub, self._old_cfg = main.HUB, main.CFG
        config_path = str(BACKEND.parent / "config.hub.json")
        main.HUB = core.Hub(str(root / "data/hub.sqlite"),
                            core.load_config(config_path), config_path)
        main.CFG = main.HUB.cfg
        self.client = TestClient(main.app)
        main.HUB.auth.create_group("home", "我的家")
        for uid, name in (("alice", "Alice"), ("bob", "Bob")):
            main.HUB.auth.create_user(uid, name, "StrongPass1!", "user", "home")
        main.HUB.auth.create_user("solo", "小索", "StrongPass1!", "user", "")
        auth = main.HUB.auth
        for uid in ("alice", "bob", "solo"):
            auth.set_notify_prefs(uid, {
                "webhook": {"enabled": True, "target": f"https://example.com/{uid}"},
            })

    def tearDown(self):
        main.HUB, main.CFG = self._old_hub, self._old_cfg
        self.env.stop()
        self.tmp.cleanup()

    def _login(self, uid: str):
        self.assertEqual(self.client.post(
            "/api/v1/login", json={"id": uid, "password": "StrongPass1!"}
        ).status_code, 200)

    def test_notify_once_dedupes_same_event(self):
        calls = []
        with patch.object(notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, title)) or {uid: True})):
            self.assertTrue(notify.notify_once(
                main.HUB.auth.db, {}, main.HUB.auth, "test:1", "bob", "内容", "标题"))
            self.assertFalse(notify.notify_once(
                main.HUB.auth.db, {}, main.HUB.auth, "test:1", "bob", "内容", "标题"))
        self.assertEqual(calls, [("bob", "标题")])

    def test_new_arrival_notifies_owner_once(self):
        calls = []
        with patch.object(notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, title, text)) or {uid: True})):
            for _ in range(2):
                main.HUB.report({"device": "alice", "device_label": "Alice",
                                 "platforms": ["taobao"],
                                 "packages": [{"platform": "taobao", "order_id": "A-9",
                                               "pickup_code": "9-9-9", "status": "arrived",
                                               "location": "东门驿站"}]})
        mine = [c for c in calls if c[0] == "alice" and c[1] == "新到件提醒"]
        self.assertEqual(len(mine), 1, "采集到新快递只通知一次")
        self.assertIn("9-9-9", mine[0][2])

    def test_manual_package_notifies_other_group_members(self):
        self._login("alice")
        calls = []
        with patch.object(notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, title, text)) or {uid: True})):
            r = self.client.post("/api/v1/packages/manual", json={
                "platform": "jd", "pickup_code": "JD-777", "location": "西门超市",
                "group_id": "home"})
        self.assertEqual(r.status_code, 200)
        notified = {c[0] for c in calls}
        self.assertIn("bob", notified)
        self.assertNotIn("alice", notified, "录入人自己不需要再收到通知")
        self.assertTrue(all(c[1] == "群内新增取件码" for c in calls))
        self.assertTrue(all("JD-777" in c[2] for c in calls))

    def test_join_request_and_accept_notifications(self):
        invite, err = main.HUB.auth.create_invite("group", "home", "admin")
        self.assertTrue(invite, err)
        calls = []
        with patch.object(notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, title, text)) or {uid: True})):
            self._login("solo")
            r = self.client.post("/api/v1/invite/request", json={"code": invite["code"]})
            self.assertEqual(r.status_code, 200)
            req_id = r.json()["request"]["id"]
            self._login("alice")
            r = self.client.post("/api/v1/join-request/resolve",
                                 json={"id": req_id, "accept": True})
            self.assertEqual(r.status_code, 200)
        titles = [(uid, title) for uid, title, _ in calls]
        self.assertIn(("alice", "入群申请待确认"), titles)
        self.assertIn(("bob", "入群申请待确认"), titles)
        self.assertIn(("solo", "入群申请结果"), titles)
        self.assertTrue(any("你已加入" in text for uid, title, text in calls
                            if uid == "solo" and title == "入群申请结果"))
        self.assertIn(("alice", "新成员加入"), titles)
        self.assertNotIn(("solo", "入群申请待确认"), titles)

    def test_apply_reject_notifies_applicant(self):
        invite, err = main.HUB.auth.create_invite("group", "home", "admin")
        self.assertTrue(invite, err)
        calls = []
        with patch.object(notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, title, text)) or {uid: True})):
            self._login("solo")
            r = self.client.post("/api/v1/invite/request", json={"code": invite["code"]})
            req_id = r.json()["request"]["id"]
            self._login("alice")
            r = self.client.post("/api/v1/join-request/resolve",
                                 json={"id": req_id, "accept": False})
            self.assertEqual(r.status_code, 200)
        titles = [(uid, title) for uid, title, _ in calls]
        self.assertIn(("solo", "入群申请结果"), titles)
        self.assertTrue(any("未通过" in text for _, title, text in calls if title == "入群申请结果"))

    def test_invite_accept_notifies_sponsor(self):
        invite, err = main.HUB.auth.create_invite("personal", "", "solo")
        self.assertTrue(invite, err)
        calls = []
        with patch.object(notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, title, text)) or {uid: True})):
            self._login("alice")
            r = self.client.post("/api/v1/invite/request",
                                 json={"code": invite["code"], "group_id": "home"})
            self.assertEqual(r.status_code, 200)
            req_id = r.json()["request"]["id"]
            self._login("solo")
            r = self.client.post("/api/v1/join-request/resolve",
                                 json={"id": req_id, "accept": True})
            self.assertEqual(r.status_code, 200)
        titles = [(uid, title) for uid, title, _ in calls]
        self.assertIn(("solo", "入群邀请待确认"), titles)
        self.assertIn(("alice", "入群申请结果"), titles)
        self.assertNotIn(("solo", "入群申请结果"), titles,
                         "刚点同意的人不需要再收到自己的结果推送")
        self.assertIn(("bob", "新成员加入"), titles)

    def test_invite_reject_notifies_sponsor(self):
        invite, err = main.HUB.auth.create_invite("personal", "", "solo")
        self.assertTrue(invite, err)
        calls = []
        with patch.object(notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, title, text)) or {uid: True})):
            self._login("alice")
            r = self.client.post("/api/v1/invite/request",
                                 json={"code": invite["code"], "group_id": "home"})
            req_id = r.json()["request"]["id"]
            self._login("solo")
            r = self.client.post("/api/v1/join-request/resolve",
                                 json={"id": req_id, "accept": False})
            self.assertEqual(r.status_code, 200)
        titles = [(uid, title) for uid, title, _ in calls]
        self.assertIn(("alice", "入群申请结果"), titles)
        self.assertNotIn(("solo", "入群申请结果"), titles)
        self.assertNotIn(("bob", "新成员加入"), titles)
        self.assertTrue(any("拒绝" in text for _, title, text in calls if title == "入群申请结果"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
