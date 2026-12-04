"""人工补填取件码：扫不到时兜底，扫到真实码后自动替换。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app import core  # noqa: E402


class PickupCodeManualTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fp-pickup-code-")
        cfg = core.load_config(None)
        cfg["dry_run"] = True
        self.hub = core.Hub(os.path.join(self.tmp.name, "hub.sqlite"), cfg)
        self.assertTrue(self.hub.auth.create_group("home", "我的家")[0])
        for uid in ("u1", "u2"):
            self.assertTrue(self.hub.auth.create_user(uid, uid, "StrongPass1!", "user", "home")[0])

    def tearDown(self):
        self.hub.db.close()
        self.tmp.cleanup()

    def _report(self, code: str = "", device: str = "u1"):
        self.hub.report({
            "device": device,
            "packages": [{
                "platform": "pdd", "order_id": "YT-MANUAL-1", "pickup_code": code,
                "tracking": "YT1234567890", "courier": "中通快递", "status": "arrived",
            }],
        })
        return "pdd:YT-MANUAL-1"

    def _item(self, key: str) -> dict:
        return next(i for i in self.hub.all_list() if i["hub_key"] == key)

    def test_manual_code_is_fallback_and_marked(self):
        key = self._report()
        self.assertIsNone(self._item(key)["pickup_code"])
        self.assertTrue(self.hub.set_pickup_code(key, "3-2-108", actor_id="u1")[0])
        item = self._item(key)
        self.assertEqual(item["pickup_code"], "3-2-108")
        self.assertEqual(item["pickup_code_source"], "manual")
        self.assertEqual(item["courier"], "中通快递")
        self.assertEqual(item["tracking"], "YT1234567890")

    def test_scanned_code_replaces_manual_for_display(self):
        key = self._report()
        self.hub.set_pickup_code(key, "3-2-108", actor_id="u1")
        self._report("5-2-301")
        item = self._item(key)
        self.assertEqual(item["pickup_code"], "5-2-301")
        self.assertEqual(item["pickup_code_source"], "scanned")
        # 手动值仍留着：真实码将来失效时还能兜底。
        self.assertEqual(item["pickup_code_manual"], "3-2-108")

    def test_empty_report_does_not_erase_manual_code(self):
        key = self._report()
        self.hub.set_pickup_code(key, "3-2-108", actor_id="u1")
        self._report()
        self._report()
        item = self._item(key)
        self.assertEqual(item["pickup_code"], "3-2-108")
        self.assertEqual(item["pickup_code_source"], "manual")

    def test_only_owner_or_admin_can_set_and_clear(self):
        key = self._report()
        self.assertFalse(self.hub.set_pickup_code(key, "X", actor_id="u2")[0])
        self.assertTrue(self.hub.set_pickup_code(key, "X", actor_id="u2", is_admin=True)[0])
        self.assertTrue(self.hub.set_pickup_code(key, "3-2-108", actor_id="u1")[0])
        self.assertTrue(self.hub.set_pickup_code(key, "", actor_id="u1")[0])
        self.assertIsNone(self._item(key)["pickup_code"])

    def test_empty_code_is_rejected_for_missing_key(self):
        self.assertFalse(self.hub.set_pickup_code("", "3-2-108", actor_id="u1")[0])
        self.assertFalse(self.hub.set_pickup_code("pdd:nope", "3-2-108", actor_id="u1")[0])


if __name__ == "__main__":
    unittest.main()
