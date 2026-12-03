"""快递存放点识别与持久化回归测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app import core  # noqa: E402
from app.location import extract_location, normalize_package  # noqa: E402


class LocationRecognitionTests(unittest.TestCase):
    def test_common_chinese_pickup_places(self):
        cases = {
            "您的快件已暂存至幸福小区2栋101王记超市，请及时领取": "幸福小区2栋101王记超市",
            "菜鸟驿站(幸福小区店) 取件码 3-1-204": "菜鸟驿站(幸福小区店)",
            "王记菜鸟裹裹超市": "王记菜鸟裹裹超市",
            "您的包裹已到兔喜生活(东门便利店)": "兔喜生活(东门便利店)",
            "丰巢快递柜": "丰巢快递柜",
            "请您到王记超市取件": "王记超市",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(extract_location(text), expected)

    def test_label_and_bracket_forms(self):
        text = ("【代收点】您的快件已暂存至示例小区驿站，"
                "地址：示例小区1栋101室快递代收点，请及时领取签收")
        self.assertEqual(extract_location(text), "示例小区1栋101室快递代收点")

    def test_goods_name_is_not_a_place(self):
        self.assertEqual(extract_location("商品：超市购物袋 取件码 5-2-301"), "")

    def test_structured_fields(self):
        node = {
            "goodsName": "超市零食大礼包",
            "stationInfo": {"address": "幸福小区8栋1号", "storeName": "幸福小区菜鸟驿站"},
        }
        self.assertEqual(extract_location(node), "幸福小区菜鸟驿站")

    def test_normalize_fills_both_fields_from_raw_trace(self):
        p = normalize_package({
            "platform": "pdd", "pickup_code": "5-2-301", "station": "",
            "track_raw": "【菜鸟驿站】您的快件已到幸福小区东门超市，地址：幸福小区3栋12号取件点",
        })
        self.assertEqual(p["station"], "幸福小区3栋12号取件点")
        self.assertEqual(p["location"], p["station"])


class LocationPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "hub.sqlite")
        cfg = core.load_config(None)
        cfg["dry_run"] = True
        self.hub = core.Hub(self.path, cfg)
        self.assertTrue(self.hub.auth.create_group("home", "我的家")[0])
        for uid in ("u1", "u2"):
            self.assertTrue(self.hub.auth.create_user(uid, uid, "secret1", "user", "home")[0])

    def tearDown(self):
        self.hub.db.close()
        self.tmp.cleanup()

    def test_report_extracts_location_when_scraper_only_sends_raw_trace(self):
        self.hub.report({
            "device": "u1",
            "packages": [{
                "platform": "pdd", "order_id": "YT1234567890", "pickup_code": "5-2-301",
                "station": "", "status": "arrived",
                "track_raw": "【代收点】您的快件已到幸福小区，地址：幸福小区1栋101室快递代收点",
            }],
        })
        row = self.hub.db.execute(
            "SELECT station, location FROM packages WHERE pickup_code=?", ("5-2-301",)
        ).fetchone()
        self.assertEqual(row["location"], "幸福小区1栋101室快递代收点")
        self.assertEqual(row["station"], row["location"])

    def test_manual_package_keeps_location_and_decorate_exposes_it(self):
        ok, _, result = self.hub.add_manual_package(
            owner_id="u1", owner="u1", group_id="home", platform="other",
            pickup_code="MANUAL1", location="王记菜鸟裹裹超市")
        self.assertTrue(ok)
        item = next(i for i in self.hub.all_list() if i["hub_key"] == result["key"])
        self.assertEqual(item["location"], "王记菜鸟裹裹超市")

    def test_only_owner_or_admin_can_correct_location(self):
        ok, _, result = self.hub.add_manual_package(
            owner_id="u1", owner="u1", group_id="home", platform="other",
            pickup_code="MANUAL2")
        self.assertTrue(ok)
        key = result["key"]
        self.assertFalse(self.hub.set_location(key, "东门取件点", actor_id="u2")[0])
        self.assertTrue(self.hub.set_location(key, "东门取件点", actor_id="u1")[0])
        row = self.hub.db.execute(
            "SELECT station, location FROM packages WHERE hub_key=?", (key,)).fetchone()
        self.assertEqual(row["location"], "东门取件点")
        self.assertEqual(row["station"], "东门取件点")
        self.assertTrue(self.hub.set_location(key, "西门菜鸟驿站", actor_id="u2", is_admin=True)[0])


if __name__ == "__main__":
    unittest.main()
