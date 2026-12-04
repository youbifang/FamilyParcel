"""入群双向确认流程：群邀请码由本人申请、群方确认；个人邀请码由群方拉人、本人确认。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app import core  # noqa: E402


class JoinRequestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "hub.sqlite")
        self.hub = core.Hub(self.path, core.load_config(None))
        auth = self.hub.auth
        # 组长 leader 属于 home 组；个人 solo 未入组。
        self.assertTrue(auth.create_group("home", "我的家")[0])
        self.assertTrue(auth.create_user("leader", "组长", "secret1", "user", "home")[0])
        self.assertTrue(auth.add_membership("leader", "home")[0])
        self.assertTrue(auth.create_user("solo", "小索", "secret1", "user", "")[0])
        self.assertTrue(auth.create_user("friend", "朋友", "secret1", "user", "")[0])

    def tearDown(self):
        self.hub.db.close()
        self.tmp.cleanup()

    # ---- 路径 A：群邀请码 → 本人申请 → 群方确认
    def test_group_invite_apply_needs_group_confirm(self):
        auth = self.hub.auth
        # 用 admin 生成群邀请码（admin 天然有权限）。
        invite, err = auth.create_invite("group", "home", "admin")
        self.assertTrue(invite, err)
        req, err = auth.request_join(invite["code"], "solo")
        self.assertTrue(req, err)
        self.assertEqual(req["kind"], "apply")
        self.assertNotIn("home", auth.user_group_ids("solo"))
        # 申请人自己看不到待确认入口，只看到"我发起的"。
        mine = auth.list_join_requests("solo")
        self.assertEqual(len(mine["incoming"]), 0)
        self.assertEqual(len(mine["outgoing"]), 1)
        # 群成员可以确认。
        incoming = auth.list_join_requests("leader")["incoming"]
        self.assertTrue(any(r["id"] == req["id"] for r in incoming))
        ok, msg = auth.resolve_join_request(req["id"], "leader", True)
        self.assertTrue(ok, msg)
        self.assertIn("home", auth.user_group_ids("solo"))
        # 处理后不再出现在待办。
        self.assertEqual(auth.list_join_requests("leader")["incoming"], [])

    def test_apply_can_be_rejected(self):
        auth = self.hub.auth
        invite, _ = auth.create_invite("group", "home", "admin")
        req, _ = auth.request_join(invite["code"], "solo")
        ok, msg = auth.resolve_join_request(req["id"], "leader", False)
        self.assertTrue(ok, msg)
        self.assertNotIn("home", auth.user_group_ids("solo"))
        row = auth.db.execute("SELECT status FROM join_requests WHERE id=?",
                              (req["id"],)).fetchone()
        self.assertEqual(row["status"], "rejected")

    def test_apply_confirm_requires_group_membership(self):
        auth = self.hub.auth
        invite, _ = auth.create_invite("group", "home", "admin")
        req, _ = auth.request_join(invite["code"], "solo")
        ok, msg = auth.resolve_join_request(req["id"], "friend", True)
        self.assertFalse(ok)
        self.assertIn("群成员", msg)

    # ---- 路径 B：个人邀请码 → 群方拉人 → 本人确认
    def test_personal_invite_pull_needs_self_confirm(self):
        auth = self.hub.auth
        invite, err = auth.create_invite("personal", "", "solo")
        self.assertTrue(invite, err)
        self.assertEqual(invite["group_id"], "")
        # 群方 leader 用个人码拉 solo 进 home，必须指定目标群。
        req, err = auth.request_join(invite["code"], "leader", "home")
        self.assertTrue(req, err)
        self.assertEqual(req["kind"], "invite")
        self.assertEqual(req["applicant_id"], "solo")
        self.assertNotIn("home", auth.user_group_ids("solo"))
        # 只有被拉者本人能确认；群方自己不能替对方点头。
        ok, _ = auth.resolve_join_request(req["id"], "leader", True)
        self.assertFalse(ok)
        incoming = auth.list_join_requests("solo")["incoming"]
        self.assertTrue(any(r["id"] == req["id"] for r in incoming))
        ok, msg = auth.resolve_join_request(req["id"], "solo", True)
        self.assertTrue(ok, msg)
        self.assertIn("home", auth.user_group_ids("solo"))

    def test_pull_requires_target_group_and_membership(self):
        auth = self.hub.auth
        invite, _ = auth.create_invite("personal", "", "solo")
        req, err = auth.request_join(invite["code"], "leader", "")
        self.assertIsNone(req)
        self.assertIn("选择", err)
        req, err = auth.request_join(invite["code"], "friend", "home")
        self.assertIsNone(req)
        self.assertIn("不在这个组", err)

    def test_duplicate_pending_request_is_rejected(self):
        auth = self.hub.auth
        invite, _ = auth.create_invite("group", "home", "admin")
        self.assertTrue(auth.request_join(invite["code"], "solo")[0])
        req, err = auth.request_join(invite["code"], "solo")
        self.assertIsNone(req)
        self.assertIn("重复", err)

    # ---- 个人建群默认组长
    def test_create_group_by_user_becomes_leader(self):
        auth = self.hub.auth
        ok, msg = auth.create_group_for_user("friend", "mini", "小家")
        self.assertTrue(ok, msg)
        self.assertEqual(auth.user("friend")["role"], "leader")
        g = auth.db.execute("SELECT leader_id FROM groups WHERE id='mini'").fetchone()
        self.assertEqual(g["leader_id"], "friend")
        self.assertIn("mini", auth.user_group_ids("friend"))
        self.assertTrue(auth.can_manage_group("friend", "mini"))


if __name__ == "__main__":
    unittest.main()
