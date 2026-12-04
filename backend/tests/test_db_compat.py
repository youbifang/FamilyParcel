"""数据库兼容层回归测试。

真实 SQLite 走完整业务链路；PostgreSQL / MySQL / SQL Server / Oracle
通过同一套 SQL 翻译器生成目标方言语句并做结构断言，避免把 SQLite 私有
语法误当成通用 SQL。
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app import auth as auth_mod  # noqa: E402
from app import core  # noqa: E402
from app import db as db_mod  # noqa: E402
from app import migrate_db  # noqa: E402
from app import server_port as port_mod  # noqa: E402


class SQLTranslationTests(unittest.TestCase):
    def test_qmark_binding_skips_literals_and_comments(self):
        sql = ("SELECT * FROM t WHERE a=? AND b='x?y' -- ? ignored\n"
               "AND c=? /* ? ignored */")
        out, params = db_mod.translate(sql, [1, 2], "postgresql")
        self.assertIn(":p0", out)
        self.assertIn(":p1", out)
        self.assertIn("'x?y'", out)
        self.assertEqual(params, {"p0": 1, "p1": 2})
        self.assertEqual(out.count("?"), 3)  # 仅剩字符串与两处注释里的问号

    def test_all_dialects_generate_valid_upsert_shapes(self):
        cases = [
            "INSERT OR IGNORE INTO settings(k,v) VALUES(?,?)",
            "INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)",
            "INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            "INSERT INTO devices(device,label,last_seen) VALUES(?,?,?) "
            "ON CONFLICT(device) DO UPDATE SET label=excluded.label,last_seen=excluded.last_seen",
        ]
        for dialect in ("sqlite", "postgresql", "mysql", "mssql", "oracle"):
            for sql in cases:
                with self.subTest(dialect=dialect, sql=sql):
                    out, params = db_mod.translate(sql, ("a", "b", "c")[:sql.count("?")], dialect)
                    self.assertTrue(out.strip())
                    self.assertEqual(len(params), sql.count("?"))
                    if dialect == "sqlite":
                        self.assertIn("INSERT", out)
                    elif dialect == "postgresql":
                        self.assertIn("ON CONFLICT", out)
                    elif dialect == "mysql":
                        self.assertTrue("INSERT IGNORE" in out or "ON DUPLICATE KEY UPDATE" in out)
                    elif dialect == "mssql":
                        self.assertIn("MERGE INTO", out)
                        self.assertNotIn("ON CONFLICT", out)
                        self.assertNotIn("INSERT OR", out)
                    else:
                        self.assertIn("MERGE INTO", out)
                        self.assertIn("FROM DUAL", out)
                        self.assertNotIn("LIMIT", out)

    def test_limit_rewrite(self):
        sql = "SELECT * FROM packages WHERE status=? ORDER BY updated_at DESC LIMIT ?"
        mssql, params = db_mod.translate(sql, ["arrived", 20], "mssql")
        self.assertIn("SELECT TOP(:p1)", mssql)
        self.assertNotIn("LIMIT", mssql)
        self.assertEqual(params["p1"], 20)

        oracle, _ = db_mod.translate(sql, ["arrived", 20], "oracle")
        self.assertIn("FETCH FIRST :p1 ROWS ONLY", oracle)
        self.assertNotIn("LIMIT", oracle)

    def test_boolean_order_rewrite(self):
        sql = "SELECT * FROM users ORDER BY (role='admin') DESC, id"
        out, _ = db_mod.translate(sql, (), "mssql")
        self.assertIn("CASE WHEN role = 'admin' THEN 1 ELSE 0 END DESC", out)
        sql2 = "SELECT * FROM packages WHERE 1=1 ORDER BY arrived_at IS NULL, arrived_at"
        out2, _ = db_mod.translate(sql2, (), "oracle")
        self.assertIn("CASE WHEN arrived_at IS NULL THEN 1 ELSE 0 END", out2)

    def test_url_normalization(self):
        cases = {
            "/tmp/fp.sqlite": ("sqlite", "sqlite"),
            "postgresql://u:p@host:5432/fp": ("postgresql", "postgresql+psycopg"),
            "mysql://u:p@host:3306/fp": ("mysql", "mysql+pymysql"),
            "mssql://u:p@host:1433/fp": ("mssql", "mssql+pymssql"),
            "oracle://u:p@host:1521/fp": ("oracle", "oracle+oracledb"),
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                url = db_mod.normalize_url(raw)
                self.assertEqual((url.get_backend_name(), url.drivername), expected)


class PortConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.port_file = Path(self.tmp.name) / "server.port"
        self.env = patch.dict(os.environ, {
            "FP_PORT_FILE": str(self.port_file),
            "FP_RESERVED_PORTS": "8791",
            "FP_RUNNING_PORT": "",
            "HUB_PORT": "",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_defaults_and_validation(self):
        self.assertEqual(port_mod.DEFAULT_PORT, 8793)
        self.assertEqual(port_mod.read_configured(), 8793)
        for bad in ("", "abc", "80", "70000", "8791", True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    port_mod.normalize(bad)
        self.assertEqual(port_mod.normalize(" 8800 "), 8800)

    def test_write_read_and_ensure_file(self):
        target = port_mod.write_port(8801)
        self.assertEqual(target, self.port_file)
        self.assertEqual(port_mod.read_configured(), 8801)
        self.assertEqual(self.port_file.read_text(encoding="utf-8").strip(), "8801")
        self.assertEqual(port_mod.ensure_file()[0], self.port_file)

    def test_running_port_prefers_runtime_env(self):
        with patch.dict(os.environ, {"FP_RUNNING_PORT": "8901", "HUB_PORT": "8793"}):
            self.assertEqual(port_mod.running_port(), 8901)
        self.port_file.write_text("8802\n", encoding="utf-8")
        with patch.dict(os.environ, {"FP_RUNNING_PORT": "", "HUB_PORT": ""}):
            self.assertEqual(port_mod.running_port(), 8802)

    def test_port_available_detects_listener(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("0.0.0.0", 0))
        listener.listen(1)
        try:
            self.assertFalse(port_mod.port_available(listener.getsockname()[1]))
        finally:
            listener.close()

    def test_write_error_mentions_host_path(self):
        blocker = Path(self.tmp.name) / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        with patch.dict(os.environ, {"FP_PORT_FILE": str(blocker / "server.port")}):
            with self.assertRaises(PermissionError) as ctx:
                port_mod.write_port(9000)
        self.assertIn("飞牛对应路径", str(ctx.exception))


class SQLiteEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "hub.sqlite")
        self.cfg = core.load_config(None)
        self.hub = core.Hub(self.path, self.cfg)

    def tearDown(self):
        self.hub.db.close()
        self.tmp.cleanup()

    def test_schema_and_pragmas(self):
        self.assertTrue(self.hub.db.has_table("packages"))
        self.assertTrue(self.hub.db.has_table("users"))
        self.assertTrue(self.hub.db.has_index("packages", "idx_status"))
        cols = {r[1] for r in self.hub.db.execute("PRAGMA table_info(packages)").fetchall()}
        self.assertIn("arrived_at_src", cols)
        self.assertIn("group_id", cols)
        self.assertIn("hidden", cols)
        self.assertTrue(self.hub.db.has_index("packages", "idx_packages_hidden"))

    def test_avatar_color_upload_reset_and_note_ids(self):
        self.assertTrue(self.hub.auth.create_group("home", "我的家")[0])
        self.assertTrue(self.hub.auth.create_user("me", "我", "secret1", "user", "home")[0])
        info = self.hub.auth.avatar_info("me")
        self.assertIn(info["avatar_color"], auth_mod.AVATAR_COLORS)
        self.assertFalse(info["has_avatar"])

        folder = os.path.join(self.tmp.name, "avatars")
        self.hub.auth.set_setting("avatar_dir", folder)
        raw = b"\x89PNG\r\n\x1a\n" + b"x" * 16
        self.assertTrue(self.hub.auth.save_avatar("me", "png", raw)[0])
        self.assertTrue(self.hub.auth.avatar_info("me")["has_avatar"])
        self.assertTrue(os.path.isfile(os.path.join(folder, "me.png")))
        self.assertFalse(self.hub.auth.save_avatar("me", "png", b"not-a-png")[0])
        self.assertTrue(self.hub.auth.clear_avatar("me")[0])
        self.assertFalse(self.hub.auth.avatar_info("me")["has_avatar"])

        self.assertTrue(self.hub.auth.add_note("home", "me", "", "带头像的留言")[0])
        note = self.hub.auth.notes_for_user("me", "home")["notes"][0]
        self.assertEqual(note["from_id"], "me")

    def test_permission_check_returns_actionable_hint(self):
        folder = os.path.join(self.tmp.name, "perm-ok")
        os.mkdir(folder)
        good = auth_mod.check_access("测试目录", folder, writable=True)
        self.assertTrue(good["ok"])

        bad = auth_mod.check_access("测试文件", os.path.join(folder, "hub.sqlite"), writable=True)
        self.assertFalse(bad["ok"])
        self.assertIn("飞牛对应路径", bad["hint"])
        self.assertIn("权限", bad["hint"])

        self.assertIn("/vol1/1000/FamilyParcel/backend/avatars",
                      auth_mod.host_path_hint("/app/avatars/a.png"))
        self.assertIn("权限", auth_mod.permission_hint("/app/data/hub.sqlite", "写入"))

        self.hub.auth.create_group("home", "我的家")
        self.hub.auth.create_user("me", "我", "secret1", "user", "home")
        wrong = os.path.join(folder, "hub.sqlite")
        with open(wrong, "wb") as fh:
            fh.write(b"")
        moved, err = self.hub.auth.set_avatar_dir(wrong)
        self.assertEqual(moved, 0)
        self.assertIn("飞牛对应路径", err)
        self.assertEqual(self.hub.auth.get_setting("avatar_dir"), "avatars")

    def test_host_path_hint_uses_fnos_data_root(self):
        """飞牛安装包的数据卷不是旧源码部署路径，自检页必须显示真实路径。"""
        with patch.dict(os.environ, {"FP_HOST_DATA_ROOT": "/vol2/@appdata/familyparcel"}):
            self.assertEqual(auth_mod.host_path_hint("/app/data/hub.sqlite"),
                             "/vol2/@appdata/familyparcel/hub.sqlite")
            self.assertEqual(auth_mod.host_path_hint("/app/data/dump/run.log"),
                             "/vol2/@appdata/familyparcel/dump/run.log")
            self.assertEqual(auth_mod.host_path_hint("/app/config.hub.json"),
                             "/vol2/@appdata/familyparcel/config.hub.json")

    def test_avatar_dir_accepts_fnos_real_path(self):
        """飞牛真实路径可直接填进头像存储，后台自动映射到容器内数据卷。"""
        root = "/vol2/@appdata/familyparcel"
        with patch.dict(os.environ, {"FP_HOST_DATA_ROOT": root}):
            self.assertEqual(auth_mod.container_path_from(root + "/avatars"),
                             "/app/data/avatars")
            self.assertEqual(auth_mod.container_path_from(root), "/app/data")
            self.assertEqual(str(self.hub.auth._avatar_dir_from(root + "/avatars")),
                             "/app/data/avatars")
            self.assertEqual(auth_mod.container_path_from("/other/path"), "/other/path")
        with patch.dict(os.environ, {"FP_HOST_DATA_ROOT": ""}):
            self.assertEqual(auth_mod.container_path_from(root + "/avatars"),
                             root + "/avatars")

    def test_managed_port_env(self):
        """单镜像下端口由宿主映射控制，应用内不可改。"""
        with patch.dict(os.environ, {"FP_PORT_MANAGED": "1", "FP_EXTERNAL_PORT": "8794"}):
            self.assertTrue(port_mod.port_managed())
            self.assertEqual(port_mod.external_port(), 8794)
        with patch.dict(os.environ, {"FP_PORT_MANAGED": "", "FP_EXTERNAL_PORT": "bad"}):
            self.assertFalse(port_mod.port_managed())
            self.assertIsNone(port_mod.external_port())

    def test_config_write_error_is_explicit(self):
        blocker = os.path.join(self.tmp.name, "not-a-dir")
        with open(blocker, "wb") as fh:
            fh.write(b"")
        with self.assertRaises(PermissionError) as ctx:
            core._write_config_file(Path(blocker) / "config.json", "{}")
        self.assertIn("飞牛对应路径", str(ctx.exception))

    def test_report_login_and_group_flow(self):
        self.hub.report({"device": "u1", "packages": [
            {"platform": "taobao", "order_id": "o1", "status": "arrived",
             "pickup_code": "A-1", "station": "驿站"},
        ], "platforms": ["taobao"], "snapshot": True})
        self.assertEqual(self.hub.stats()["arrived"], 1)

        ok, msg = self.hub.auth.create_group("home", "我的家")
        self.assertTrue(ok, msg)
        self.assertTrue(self.hub.auth.add_membership("admin", "home")[0])
        ok, msg = self.hub.auth.create_user("me", "我", "secret1", "user", "home")
        self.assertTrue(ok, msg)
        self.assertTrue(self.hub.auth.add_membership("me", "home")[0])
        self.assertTrue(self.hub.auth.set_share("me", "home", True)[0])

        token, msg = self.hub.auth.login("me", "secret1")
        self.assertTrue(token, msg)
        self.assertEqual(self.hub.auth.session_user(token)["id"], "me")

        invite, err = self.hub.auth.create_invite("group", "home", "admin")
        self.assertTrue(invite, err)
        ok, msg = self.hub.auth.create_user("friend", "家人", "secret2", "user", "")
        self.assertTrue(ok, msg)
        gid, msg = self.hub.auth.join_invite(invite["code"], "friend")
        self.assertEqual(gid, "home")
        self.assertIn("home", self.hub.auth.user_group_ids("friend"))

        self.assertTrue(self.hub.auth.add_note("home", "me", "friend", "我到驿站了")[0])
        result = self.hub.auth.notes_for_user("friend", "home")
        notes = result["notes"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["text"], "我到驿站了")
        self.assertFalse(notes[0]["read"])
        self.assertTrue(self.hub.auth.mark_note_read("friend", notes[0]["id"])[0])
        result = self.hub.auth.notes_for_user("friend", "home")
        self.assertTrue(result["notes"][0]["read"])
        self.assertTrue(self.hub.auth.add_note("home", "me", "", "全体成员请注意")[0])
        self.assertTrue(self.hub.auth.notes_for_user("me", "home")["notes"][0]["read"])

        self.assertTrue(self.hub.auth.set_notify_prefs("me", {
            "bark": {"enabled": True, "target": "abc123456"},
            "telegram": {"enabled": True, "target": "123456789:AA" + "x" * 33 + "|123456789"},
        })[0])
        prefs = self.hub.auth.notify_prefs("me")
        self.assertTrue(prefs["bark"]["enabled"])
        self.assertTrue(prefs["telegram"]["enabled"])
        self.assertIn("wecom", prefs)

    def test_note_hide_keeps_admin_record(self):
        self.assertTrue(self.hub.auth.create_group("home", "我的家")[0])
        self.assertTrue(self.hub.auth.create_user("me", "我", "secret1", "user", "home")[0])
        self.assertTrue(self.hub.auth.add_membership("me", "home")[0])
        for i in range(12):
            self.assertTrue(self.hub.auth.add_note("home", "admin", "", f"留言{i}")[0])

        first = self.hub.auth.notes_for_user("me", "home", limit=5, offset=0)
        self.assertEqual(first["total"], 12)
        self.assertEqual(len(first["notes"]), 5)
        hidden_ids = [n["id"] for n in first["notes"][:2]]
        self.assertEqual(self.hub.auth.hide_notes("me", hidden_ids, True), 2)

        after = self.hub.auth.notes_for_user("me", "home", limit=5, offset=0)
        self.assertEqual(after["total"], 10)
        self.assertEqual(after["hidden_total"], 2)
        self.assertEqual(self.hub.auth.hide_all_notes("me", "home"), 10)
        self.assertEqual(self.hub.auth.notes_for_user("me", "home")["total"], 0)

        admin = self.hub.auth.admin_notes("home", "", 20, 0)
        self.assertEqual(admin["total"], 12)
        self.assertEqual(admin["hidden_total"], 12)
        self.assertIn("我", admin["notes"][0]["hidden_by"])

    def test_upserts_and_concurrent_visibility(self):
        self.hub.auth.set_setting("login_slide", "1")
        self.assertEqual(self.hub.auth.get_setting("login_slide"), "1")
        self.hub.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", ("k", "v1"))
        self.hub.db.commit()
        self.hub.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", ("k", "v2"))
        self.hub.db.commit()
        row = self.hub.db.execute("SELECT v FROM meta WHERE k=?", ("k",)).fetchone()
        self.assertEqual(row["v"], "v2")

        ok, msg = self.hub.auth.create_group("g2", "二组")
        self.assertTrue(ok, msg)
        groups = self.hub.auth.list_groups()
        self.assertTrue(any(g["id"] == "g2" for g in groups))

    def test_manual_package_entry(self):
        ok, msg, result = self.hub.add_manual_package(
            owner_id="admin", owner="管理员", group_id="default",
            platform="other", pickup_code="M-9527", goods="朋友送的")
        self.assertTrue(ok, msg)
        self.assertTrue(result["key"].startswith("manual:"))
        row = self.hub.db.execute(
            "SELECT * FROM packages WHERE hub_key=?", (result["key"],)).fetchone()
        self.assertEqual(row["pickup_code"], "M-9527")
        self.assertEqual(row["status"], core.ARRIVED)
        self.assertEqual(row["platform"], "other")
        self.assertEqual(row["goods"], "朋友送的")
        self.assertEqual(row["arrived_at_src"], "platform")
        items = self.hub.all_list(groups=None)
        self.assertTrue(any(i["hub_key"] == result["key"] for i in items))

    def test_private_package_visibility(self):
        ok, msg, result = self.hub.add_manual_package(
            owner_id="me", owner="我", group_id="default",
            platform="jd", pickup_code="P-0001")
        self.assertTrue(ok, msg)
        key = result["key"]
        self.assertTrue(self.hub.set_hidden(key, True))

        # 本人仍能看见，其他成员按隐私过滤看不到；管理员管理视角仍可见。
        mine = self.hub.all_list(groups=["default"], privacy_owner="me")
        other = self.hub.all_list(groups=["default"], privacy_owner="friend")
        admin = self.hub.all_list(groups=None, viewer=None)
        self.assertIn(key, [i["hub_key"] for i in mine])
        self.assertNotIn(key, [i["hub_key"] for i in other])
        self.assertIn(key, [i["hub_key"] for i in admin])
        self.assertTrue(next(i for i in admin if i["hub_key"] == key)["hidden"])

        # 取消隐藏后群里恢复可见。
        self.assertTrue(self.hub.set_hidden(key, False))
        other = self.hub.all_list(groups=["default"], privacy_owner="friend")
        self.assertIn(key, [i["hub_key"] for i in other])

    def test_row_compat(self):
        row = self.hub.db.execute("SELECT id,username FROM users WHERE id=?", ("admin",)).fetchone()
        self.assertEqual(row[0], "admin")
        self.assertEqual(row["username"], "admin")
        self.assertIn("id", row.keys())
        self.assertEqual(dict(row)["id"], "admin")


class MigrationTests(unittest.TestCase):
    def test_sqlite_to_sqlite_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src.sqlite")
            dst = os.path.join(tmp, "dst.sqlite")
            hub = core.Hub(src, core.load_config(None))
            self.assertTrue(hub.auth.create_group("home", "我的家")[0])
            self.assertTrue(hub.auth.create_user("me", "我", "secret1", "user", "home")[0])
            hub.db.close()

            counts = migrate_db.migrate(src, dst)
            # 取消默认家庭后，新库只有显式创建的 home 组。
            self.assertEqual(counts["groups"], 1)
            self.assertEqual(counts["users"], 2)

            target = db_mod.open_db(dst)
            try:
                ids = [r["id"] for r in target.execute("SELECT id FROM users")]
                self.assertIn("me", ids)
            finally:
                target.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
