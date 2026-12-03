"""取消默认家庭后的注册 / 私有空间 / 邀请码位置回归测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app import auth as auth_mod  # noqa: E402
from app import core  # noqa: E402


class NoDefaultGroupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "hub.sqlite")
        self.hub = core.Hub(self.path, core.load_config(None))

    def tearDown(self):
        self.hub.db.close()
        self.tmp.cleanup()

    def test_fresh_install_has_no_default_group(self):
        ids = [g["id"] for g in self.hub.auth.list_groups()]
        self.assertNotIn("default", ids)
        admin = self.hub.auth.user("admin")
        self.assertEqual(admin["group_id"], "")
        self.assertEqual(self.hub.auth.user_group_ids("admin"), [])

    def test_create_user_without_group_and_with_group(self):
        self.assertTrue(self.hub.auth.create_group("home", "我的家")[0])
        self.assertTrue(self.hub.auth.create_user("solo", "小索", "secret1", "user", "")[0])
        self.assertEqual(self.hub.auth.user("solo")["group_id"], "")
        self.assertEqual(self.hub.auth.user_group_ids("solo"), [])
        self.assertTrue(self.hub.auth.create_user("mom", "Mom", "secret1", "user", "home")[0])
        self.assertEqual(self.hub.auth.user_group_ids("mom"), ["home"])

    def test_personal_space_visible_only_to_owner(self):
        self.assertTrue(self.hub.auth.create_user("solo", "小索", "secret1", "user", "")[0])
        self.assertTrue(self.hub.auth.create_user("other", "别人", "secret1", "user", "")[0])
        solo = self.hub.auth.user("solo")
        other = self.hub.auth.user("other")
        # 私有空间自动进入可见组，但不写进 groups / memberships。
        self.assertIn(auth_mod.self_gid("solo"), self.hub.auth.visible_groups(solo))
        self.assertNotIn(auth_mod.self_gid("solo"), self.hub.auth.visible_groups(other))
        self.assertNotIn(auth_mod.self_gid("solo"),
                         [g["id"] for g in self.hub.auth.list_groups()])
        self.assertNotIn(auth_mod.self_gid("solo"), self.hub.auth.user_group_ids("solo"))

    def test_ungrouped_report_lands_in_private_space_and_is_queryable(self):
        self.assertTrue(self.hub.auth.create_user("solo", "小索", "secret1", "user", "")[0])
        self.hub.report({"device": "solo", "device_label": "小索", "packages": [{
            "platform": "taobao", "pickup_code": "7788", "status": "arrived",
            "location": "菜鸟驿站",
        }]})
        rows = self.hub.all_list(groups=[auth_mod.self_gid("solo")], viewer="solo",
                                 privacy_owner="solo")
        self.assertTrue(any(r["pickup_code"] == "7788" for r in rows))
        self.assertEqual(rows[0]["group_id"], auth_mod.self_gid("solo"))
        # 别人按自己的私有空间查不到。
        others = self.hub.all_list(groups=[auth_mod.self_gid("other")], viewer="other",
                                   privacy_owner="other")
        self.assertFalse(any(r["pickup_code"] == "7788" for r in others))

    def test_personal_invite_requires_a_real_group(self):
        self.assertTrue(self.hub.auth.create_user("solo", "小索", "secret1", "user", "")[0])
        invite, msg = self.hub.auth.create_invite("personal", "", "solo")
        self.assertIsNone(invite)
        self.assertIn("还没有加入家庭组", msg)
        # 建组后，单人组可以生成个人邀请码；对方加入后本人自动晋升组长。
        self.assertTrue(self.hub.auth.create_group("home", "我的家")[0])
        self.assertTrue(self.hub.auth.add_membership("solo", "home", primary=True)[0])
        invite, msg = self.hub.auth.create_invite("personal", "home", "solo")
        self.assertTrue(invite, msg)
        self.assertTrue(self.hub.auth.create_user("friend", "朋友", "secret1", "user", "")[0])
        gid, msg = self.hub.auth.join_invite(invite["code"], "friend")
        self.assertEqual(gid, "home")
        self.assertEqual(self.hub.auth.user("solo")["role"], "leader")

    def test_group_invite_still_needs_authorization(self):
        self.assertTrue(self.hub.auth.create_group("home", "我的家")[0])
        self.assertTrue(self.hub.auth.create_user("mom", "Mom", "secret1", "user", "home")[0])
        invite, msg = self.hub.auth.create_invite("group", "home", "mom")
        self.assertIsNone(invite)
        self.assertIn("授权", msg)


if __name__ == "__main__":
    unittest.main()
