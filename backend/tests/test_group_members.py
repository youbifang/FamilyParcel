"""群组成员查看与组长剔除：成员只读，剔除后数据保留但移回个人空间。"""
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

_TMP = tempfile.mkdtemp(prefix="fp-group-members-import-")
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
from app.auth import self_gid  # noqa: E402


class GroupMemberTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fp-group-members-")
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
        self._old_hub, self._old_cfg = main.HUB, main.CFG
        config_path = str(BACKEND.parent / "config.hub.json")
        main.HUB = core.Hub(str(root / "data/hub.sqlite"),
                            core.load_config(config_path), config_path)
        main.CFG = main.HUB.cfg
        self.client = TestClient(main.app)
        auth = main.HUB.auth
        auth.create_group("home", "我的家")
        auth.create_user("leader", "组长", "StrongPass1!", "leader", "home")
        auth.create_user("bob", "小明", "StrongPass1!", "user", "home")
        auth.set_group_leader("home", "leader")
        for uid in ("leader", "bob"):
            auth.set_notify_prefs(uid, {
                "webhook": {"enabled": True, "target": f"https://example.com/{uid}"},
            })
        main.HUB.add_manual_package(
            owner_id="bob", owner="小明", group_id="home",
            platform="jd", pickup_code="JD-KICK-1")

    def tearDown(self):
        main.HUB, main.CFG = self._old_hub, self._old_cfg
        self.env.stop()
        self.tmp.cleanup()

    def _login(self, uid: str):
        self.assertEqual(self.client.post(
            "/api/v1/login", json={"id": uid, "password": "StrongPass1!"}
        ).status_code, 200)

    def test_member_can_view_but_cannot_remove(self):
        self._login("bob")
        r = self.client.get("/api/v1/groups/members?group_id=home")
        self.assertEqual(r.status_code, 200)
        self.assertIn("bob", [m["id"] for m in r.json()["members"]])
        r = self.client.post("/api/v1/groups/member/remove",
                             json={"group_id": "home", "id": "leader"})
        self.assertEqual(r.status_code, 400)

    def test_leader_kick_keeps_data_and_notifies(self):
        calls = []
        with patch.object(notify, "notify_user",
                          side_effect=lambda cfg, auth, uid, text, title="", **kw: (
                              calls.append((uid, title, text)) or {uid: True})):
            self._login("leader")
            r = self.client.post("/api/v1/groups/member/remove",
                                 json={"group_id": "home", "id": "bob"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(main.HUB.auth.is_member("bob", "home"))

        row = main.HUB.auth.db.execute(
            "SELECT group_id FROM packages WHERE pickup_code=?", ("JD-KICK-1",)).fetchone()
        self.assertIsNotNone(row, "取件记录不能被删除")
        self.assertEqual(row["group_id"], self_gid("bob"))

        items = self.client.get("/api/v1/all").json()["items"]
        self.assertFalse(any(i.get("pickup_code") == "JD-KICK-1" for i in items),
                         "组内看板不再显示被剔除成员的数据")

        self._login("bob")
        own = self.client.get("/api/v1/all").json()["items"]
        self.assertTrue(any(i.get("pickup_code") == "JD-KICK-1" for i in own),
                        "被剔除者仍能在个人空间看到自己的历史记录")

        titles = [(uid, title) for uid, title, _ in calls]
        self.assertIn(("bob", "群成员剔除"), titles)
        self.assertTrue(any("没有被删除" in text for _, title, text in calls
                            if title == "群成员剔除"))

    def test_leader_can_transfer_without_member_manage_switch(self):
        """组长转让不依赖「组员管理」开关，候选必须来自当前组成员。"""
        # 即便关闭组员管理开关，现任组长仍可转让：先关掉以覆盖该场景。
        main.HUB.auth.db.execute(
            "UPDATE groups SET leader_can_invite=0 WHERE id='home'")
        main.HUB.auth.db.commit()

        self._login("leader")
        # 转让候选接口只要求是当前组成员，组长一定能拿到。
        r = self.client.get("/api/v1/groups/members?group_id=home")
        self.assertEqual(r.status_code, 200)
        candidates = [m["id"] for m in r.json()["members"]]
        self.assertIn("bob", candidates)
        self.assertIn("leader", candidates)
        self.assertNotIn("admin", candidates)

        # 即使没开组员管理，现任组长依然能完成转让。
        r = self.client.post("/api/v1/groups/transfer",
                             json={"group_id": "home", "to_id": "bob"})
        self.assertEqual(r.status_code, 200)
        row = main.HUB.auth.db.execute(
            "SELECT leader_id FROM groups WHERE id=?", ("home",)).fetchone()
        self.assertEqual(row["leader_id"], "bob")


    def test_empty_transfer_target_never_revokes_leader(self):
        """回归：转让候选为空时点确认，不能把现任组长撤销/降级。"""
        auth = main.HUB.auth
        self.assertEqual(
            auth.db.execute("SELECT leader_id FROM groups WHERE id='home'").fetchone()["leader_id"],
            "leader")
        self._login("leader")
        for body in ({"group_id": "home", "to_id": ""},
                     {"group_id": "home", "to_id": "   "},
                     {"group_id": "home"}):
            r = self.client.post("/api/v1/groups/transfer", json=body)
            self.assertEqual(r.status_code, 400, f"空目标不应成功：{body}")
            row = auth.db.execute("SELECT leader_id FROM groups WHERE id='home'").fetchone()
            self.assertEqual(row["leader_id"], "leader", "组长不能被清空")
            self.assertEqual(auth.user("leader")["role"], "leader", "组长不能被降级")

    def test_transfer_to_non_member_rejected(self):
        """接任人必须已是本组成员，否则不变更组长。"""
        auth = main.HUB.auth
        auth.create_user("outsider", "外人", "StrongPass1!", "user", "")
        self._login("leader")
        r = self.client.post("/api/v1/groups/transfer",
                             json={"group_id": "home", "to_id": "outsider"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(
            auth.db.execute("SELECT leader_id FROM groups WHERE id='home'").fetchone()["leader_id"],
            "leader")

    def test_leader_can_manage_by_default(self):
        """组长默认即可管理本组成员，不依赖任何后台开关。"""
        auth = main.HUB.auth
        self.assertTrue(auth.can_manage_members(auth.user("leader")))
        # 新建组的组长同样默认具备管理权限。
        auth.create_group("home2", "第二组")
        auth.create_user("leader2", "组长2", "StrongPass1!", "leader", "home2")
        auth.set_group_leader("home2", "leader2")
        self.assertTrue(auth.can_manage_members(auth.user("leader2")))

    def test_manage_permission_ignores_legacy_switch(self):
        """回归：即便旧的 leader_can_invite 开关被关掉，组长依然能管理。"""
        auth = main.HUB.auth
        auth.db.execute(
            "UPDATE groups SET leader_can_invite=0 WHERE id='home'")
        auth.db.commit()
        self.assertTrue(auth.can_manage_members(auth.user("leader")))
        self._login("leader")
        # 组长接口（读取本组成员）不再因旧开关关闭而 403。
        r = self.client.get("/api/v1/leader/members")
        self.assertEqual(r.status_code, 200)
        self.assertIn("bob", [m["id"] for m in r.json()["members"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
