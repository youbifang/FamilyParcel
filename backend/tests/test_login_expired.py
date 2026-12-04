"""登录态过期回调：站内留言 + 个人渠道通知 + 当日去重，扫码恢复后重置。"""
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

_TMP = tempfile.mkdtemp(prefix="fp-login-expired-import-")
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

from app import core, main  # noqa: E402


class LoginExpiredTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fp-login-expired-")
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
        # 每个用例用全新 HUB，避免 meta 去重标记在用例间串味。
        self._old_hub, self._old_cfg = main.HUB, main.CFG
        config_path = str(BACKEND.parent / "config.hub.example.json")
        main.HUB = core.Hub(str(root / "data/hub.sqlite"),
                            core.load_config(config_path), config_path)
        main.CFG = main.HUB.cfg
        self.client = TestClient(main.app)
        main.HUB.auth.create_group("home", "我的家")
        for uid, name in (("alice", "Alice"), ("bob", "Bob")):
            main.HUB.auth.create_user(uid, name, "StrongPass1!", "user", "home")
        for uid in ("alice", "bob"):
            main.HUB.auth.set_notify_prefs(uid, {
                "webhook": {"enabled": True, "target": f"https://example.com/{uid}"},
            })

    def tearDown(self):
        main.HUB, main.CFG = self._old_hub, self._old_cfg
        self.env.stop()
        self.tmp.cleanup()

    def _expired(self, account="alice", platform="jd", authed=True, **kw):
        headers = {"X-Hub-Token": main.CFG.get("token", "")} if authed else {}
        return self.client.post("/api/v1/login-expired", json={
            "account": account, "platform": platform, "display": "京东",
            "note": "页面跳转登录页", **kw,
        }, headers=headers)

    def test_machine_auth_required(self):
        # 显式给 CFG 设置 token，验证机器接口确实校验；测完还原避免影响其他用例。
        old = main.CFG.get("token", "")
        main.CFG["token"] = "test-machine-token"
        try:
            self.assertEqual(self._expired(authed=False).status_code, 401)
            self.assertEqual(self._expired().status_code, 200)
        finally:
            main.CFG["token"] = old

    def test_expired_writes_note_and_notifies_owner(self):
        calls = []
        with patch.object(main.notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, text, title)) or {uid: True})):
            r = self._expired()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["sent"])

        # 只通知本人，不惊动组内其他人。
        self.assertEqual([c[0] for c in calls], ["alice"])
        self.assertIn("京东已过期，请重新扫码登录", calls[0][1])

        # 系统留言落在本人可见范围，发送人显示为「系统通知」。
        notes = main.HUB.auth.notes_for_user("alice")["notes"]
        sys_note = [n for n in notes if "登录已过期" in n["text"]]
        self.assertEqual(len(sys_note), 1)
        self.assertEqual(sys_note[0]["from"], "系统通知")
        self.assertEqual(sys_note[0]["to_id"], "alice")
        self.assertFalse(sys_note[0]["mine"])
        # 组内其他成员看不到这条定向留言。
        self.assertFalse(any("登录已过期" in n["text"]
                             for n in main.HUB.auth.notes_for_user("bob")["notes"]))

    def test_same_day_deduped(self):
        with patch.object(main.notify, "notify_user", return_value={"webhook": True}):
            self.assertTrue(self._expired().json()["sent"])
            second = self._expired()
        self.assertFalse(second.json()["sent"])
        self.assertEqual(second.json()["reason"], "今日已提醒")
        notes = main.HUB.auth.notes_for_user("alice")["notes"]
        self.assertEqual(sum(1 for n in notes if "登录已过期" in n["text"]), 1)

    def test_recovered_clears_dedup_for_next_expiry(self):
        calls = []
        with patch.object(main.notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append(uid) or {uid: True})):
            self.assertTrue(self._expired().json()["sent"])
            self.assertFalse(self._expired().json()["sent"])
            self.assertTrue(self._expired(recovered=True).json()["cleared"])
            self.assertTrue(self._expired().json()["sent"])
        # 两次真实失效都要推送，不能被事件去重吞掉。
        self.assertEqual(calls, ["alice", "alice"])

    def test_unknown_user_skipped(self):
        r = self._expired(account="nobody")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["skipped"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
