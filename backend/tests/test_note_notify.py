"""家人留言应通过各自配置的通知渠道推送给接收人，且不通知发送者本人。"""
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

_TMP = tempfile.mkdtemp(prefix="fp-note-notify-import-")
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


class NoteNotifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fp-note-notify-")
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
        main.HUB.auth.create_group("home", "我的家")
        for uid, name in (("alice", "Alice"), ("bob", "Bob"), ("carol", "Carol")):
            main.HUB.auth.create_user(uid, name, "StrongPass1!", "user", "home")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _login(self, uid: str):
        self.assertEqual(self.client.post(
            "/api/v1/login", json={"id": uid, "password": "StrongPass1!"}
        ).status_code, 200)

    def test_group_note_notifies_other_members_not_sender(self):
        # 给三人各配一个 webhook 渠道，便于观察谁被通知。
        for uid in ("alice", "bob", "carol"):
            main.HUB.auth.set_notify_prefs(uid, {
                "webhook": {"enabled": True, "target": f"https://example.com/{uid}"},
            })
        self._login("alice")
        calls = []
        with patch.object(main.notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, text, title)) or {uid: True})):
            r = self.client.post("/api/v1/notes", json={
                "group_id": "home", "text": "记得取快递",
            })
        self.assertEqual(r.status_code, 200)
        notified = {c[0] for c in calls}
        self.assertIn("bob", notified)
        self.assertIn("carol", notified)
        self.assertNotIn("alice", notified, "不应通知发送者本人")
        self.assertTrue(all("家庭留言" in c[2] for c in calls))
        self.assertTrue(all("记得取快递" in c[1] for c in calls))

    def test_direct_note_notifies_only_target(self):
        for uid in ("alice", "bob", "carol"):
            main.HUB.auth.set_notify_prefs(uid, {
                "webhook": {"enabled": True, "target": f"https://example.com/{uid}"},
            })
        self._login("alice")
        calls = []
        with patch.object(main.notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append(uid) or {uid: True})):
            r = self.client.post("/api/v1/notes", json={
                "group_id": "home", "to_id": "bob", "text": "给你的留言",
            })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(calls, ["bob"])

    def test_notify_failure_does_not_break_note(self):
        self._login("alice")
        with patch.object(main.notify, "notify_user", side_effect=RuntimeError("boom")):
            r = self.client.post("/api/v1/notes", json={
                "group_id": "home", "text": "留言仍要成功",
            })
        self.assertEqual(r.status_code, 200)
        # 留言本身确实落库。
        notes = main.HUB.auth.notes_for_user("bob")["notes"]
        self.assertTrue(any(n["text"] == "留言仍要成功" for n in notes))


if __name__ == "__main__":
    unittest.main(verbosity=2)
