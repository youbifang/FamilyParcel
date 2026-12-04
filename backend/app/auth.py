#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用户 / 组 / 成员关系 / 邀请码 / 留言 / 会话 / 设置。

v4.0：一个用户可以加入多个家庭组；每个组成员关系单独控制是否共享取件码。
组邀请码与个人邀请码均为 15 分钟有效、点击立即刷新。
密码只存 salt + PBKDF2-HMAC-SHA256，会话只把随机 token 放进 HttpOnly Cookie。
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import db as db_mod
from . import server_port as port_mod
from .notify import CHANNEL_IDS, CHANNEL_LABELS

PBKDF2_ROUNDS = 180_000
INVITE_TTL = 15 * 60

# 表结构统一在 db.py 中以方言无关的方式定义。
DEFAULT_SETTINGS = {
    "allow_register": "0",
    "allow_self_edit_password": "0",
    "allow_self_edit_username": "0",
    "admin_view_groups": "",   # "" = 全部组；否则逗号分隔的组 id
    "login_captcha": "0",
    "login_slide": "0",
    "overdue_hours": "72",
    "smtp_host": "",
    "smtp_port": "465",
    "smtp_user": "",
    "smtp_pass": "",
    "smtp_from": "",
    "avatar_dir": "avatars",  # 相对路径以 backend 目录为基准；也可填容器内绝对路径或飞牛真实路径（自动映射）
    "server_port": "",        # 为空表示使用默认端口；实际端口以 data/server.port 为准
}

ID_RE = re.compile(r"[a-z0-9_]{2,24}")
# 没有加入任何家庭组的成员，其取件码放到个人私有空间。这个组不写进 groups 表，
# 不出现在组列表 / 邀请码里，只有本人看得到（visible_groups 里显式带上）。
SELF_GROUP_PREFIX = "self:"


def self_gid(uid: str) -> str:
    return f"{SELF_GROUP_PREFIX}{uid}"


AVATAR_EXTS = ("png", "jpg", "jpeg", "webp", "gif")
AVATAR_COLORS = (
    "#6366f1", "#8b5cf6", "#0ea5e9", "#14b8a6", "#f59e0b",
    "#f43f5e", "#ec4899", "#3b82f6", "#10b981", "#a855f7",
)

PERM_FIX = ("请给数据目录开启读写权限：飞牛应用可在「应用设置」中重启应用，"
            "Docker 部署请检查 :ro 挂载并重启对应的 FamilyParcel 容器。")

# 容器内路径 → 飞牛宿主机路径，便于用户直接找到目录授权。
PERM_HOST_MAP = (
    ("/app/data", "/vol1/1000/FamilyParcel/data"),
    ("/app/dump", "/vol1/1000/FamilyParcel/dump"),
    ("/app/state", "/vol1/1000/FamilyParcel/state"),
    ("/app/avatars", "/vol1/1000/FamilyParcel/backend/avatars"),
    ("/app/frontend", "/vol1/1000/FamilyParcel/frontend-dist"),
    ("/app/admin", "/vol1/1000/FamilyParcel/admin-dist"),
    ("/app/config.hub.json", "/vol1/1000/FamilyParcel/config.hub.json"),
)


def host_path_hint(path: Path | str) -> str:
    """把容器内路径翻译成飞牛上的实际路径，提示里直接可用。

    单镜像 / 飞牛安装包下，数据卷根由 FP_HOST_DATA_ROOT 提供（飞牛包传
    TRIM_PKGVAR），dump/state/avatars/config.hub.json 都软链到卷内；不再写死
    旧源码部署的 /vol1/1000/FamilyParcel，避免自检页给出错误路径。
    """
    raw = str(path)
    root = os.getenv("FP_HOST_DATA_ROOT", "").strip().rstrip("/")
    if root:
        if raw == "/app/config.hub.json":
            return root + "/config.hub.json"
        for container in ("/app/data", "/app/dump", "/app/state", "/app/avatars"):
            if raw == container or raw.startswith(container + "/"):
                return root + raw[len(container):]
        return raw
    for container, host in PERM_HOST_MAP:
        if raw == container or raw.startswith(container + "/"):
            return host + raw[len(container):]
    return raw


def container_path_from(raw: str) -> str:
    """把后台填写的飞牛真实路径翻译成容器内挂载路径。

    飞牛应用的数据卷是 ``/vol2/@appdata/familyparcel:/app/data``，用户看到的是
    前者，而 API 进程只能访问后者。填真实绝对路径时自动做正向映射，避免头像
    目录因为路径不存在而上传失败；普通 Docker 部署未设置 FP_HOST_DATA_ROOT
    时，行为保持不变。
    """
    value = str(raw).strip()
    root = os.getenv("FP_HOST_DATA_ROOT", "").strip().rstrip("/")
    if not root or not value.startswith("/"):
        return value
    if value == root:
        return "/app/data"
    if value.startswith(root + "/"):
        return "/app/data" + value[len(root):]
    return value


def permission_hint(path: Path | str, action: str = "写入") -> str:
    p = Path(path)
    return (f"{action}失败：{p} 不存在、不可读或无写入权限。"
            f"飞牛对应路径：{host_path_hint(p)}。{PERM_FIX}")


def runtime_path(env_key: str, container_default: str, local_relative: str) -> Path:
    """容器里用 /app 路径；本机开发时回退到项目内路径，避免误报权限异常。"""
    raw = os.getenv(env_key, container_default)
    p = Path(raw)
    if str(p).startswith("/app") and not Path("/app").exists():
        p = Path(__file__).resolve().parent.parent.parent / local_relative
    return p


def check_access(name: str, path: Path | str, *, writable: bool = False,
                 file: bool = False, may_create: bool = False) -> dict:
    """只读地检查一个路径的可用性；不修改业务数据。"""
    p = Path(path)
    item = {"name": name, "path": str(p), "host_path": host_path_hint(p),
            "writable": writable, "ok": True, "hint": ""}

    def bad(reason: str) -> dict:
        item.update(ok=False, hint=f"{reason}。飞牛对应路径：{item['host_path']}。{PERM_FIX}")
        return item

    if not p.exists():
        if may_create:
            parent = p.parent
            while not parent.exists() and parent != parent.parent:
                parent = parent.parent
            if os.access(parent, os.W_OK):
                return item
        return bad("目录/文件不存在" if not file else "文件不存在")
    if file:
        if not p.is_file():
            return bad("不是文件")
        if not os.access(p, os.R_OK):
            return bad("文件不可读")
        if writable and not os.access(p, os.W_OK):
            return bad("文件不可写")
        return item
    if not p.is_dir():
        return bad("不是目录")
    if writable:
        try:
            with tempfile.NamedTemporaryFile(dir=p, prefix=".fp-perm-", delete=True):
                pass
        except OSError:
            return bad("目录不可写")
    return item


def random_avatar_color() -> str:
    """注册时给默认字母头像分配一个固定底色。"""
    return secrets.choice(AVATAR_COLORS)


def fallback_avatar_color(uid: str) -> str:
    """老数据没有底色时，用 id 生成稳定颜色，避免每次刷新都变。"""
    digest = hashlib.md5((uid or "").encode("utf-8")).hexdigest()
    return AVATAR_COLORS[int(digest, 16) % len(AVATAR_COLORS)]


def valid_avatar_color(color: str | None) -> str:
    return color if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "#6366f1"


def valid_avatar_bytes(ext: str, raw: bytes) -> bool:
    """只做文件签名校验，不依赖 Pillow。"""
    ext = (ext or "").lower().lstrip(".")
    if ext not in AVATAR_EXTS or not raw:
        return False
    if ext == "png":
        return raw.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in ("jpg", "jpeg"):
        return raw.startswith(b"\xff\xd8\xff")
    if ext == "gif":
        return raw.startswith((b"GIF87a", b"GIF89a"))
    if ext == "webp":
        return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def default_avatar_svg(name: str, color: str | None) -> str:
    """未上传头像时：有用户名取首字，否则显示通用人形图标。"""
    safe_color = valid_avatar_color(color)
    label = (name or "").strip()[:1]
    if label:
        inner = (f'<text x="48" y="49" text-anchor="middle" dominant-baseline="central" '
                 f'font-family="Inter,system-ui,sans-serif" font-size="38" font-weight="700" '
                 f'fill="#ffffff">{html.escape(label)}</text>')
    else:
        inner = ('<circle cx="48" cy="37" r="14" fill="#ffffff" opacity=".95"/>'
                 '<path d="M20 84c3-16 14-24 28-24s25 8 28 24" fill="#ffffff" opacity=".95"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
            f'<rect width="96" height="96" rx="26" fill="{safe_color}"/>{inner}</svg>')


def now_iso() -> str:
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="seconds")


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                             bytes.fromhex(salt), PBKDF2_ROUNDS)
    return dk.hex(), salt


def verify_password(password: str, pass_hash: str, salt: str) -> bool:
    try:
        calc, _ = hash_password(password, salt)
        return hmac.compare_digest(calc, pass_hash)
    except Exception:
        return False


def _serialized(cls):
    """把类里的每个公开方法包进同一把可重入锁。

    SQLite 连接是单例且 check_same_thread=False；FastAPI 同步接口跑在线程池里，
    多个线程同时 execute/commit 会报 InterfaceError / cannot start a transaction
    within a transaction，表现为后台并发请求偶发 500。这里统一串行化。
    """
    for name, fn in list(cls.__dict__.items()):
        if name.startswith('_') or not callable(fn):
            continue
        def wrap(func):
            @functools.wraps(func)
            def inner(self, *args, **kwargs):
                with self.lock:
                    return func(self, *args, **kwargs)
            return inner
        setattr(cls, name, wrap(fn))
    return cls


@_serialized
class Auth:
    def __init__(self, db: db_mod.Database, lock=None):
        self.lock = lock if lock is not None else threading.RLock()
        self.db = db
        db_mod.ensure_schema(db, db_mod.AUTH_TABLES)
        if not db.has_column("groups", "leader_id"):
            db.add_column("groups", "leader_id", length=64)
        if not db.has_column("groups", "leader_can_invite"):
            db.add_column("groups", "leader_can_invite", kind="bool", default=1)
        # 默认组长即可管理本组成员：老库里关掉的组一次性改为开启（用户仍可在后台手动关闭）。
        if db.has_column("groups", "leader_can_invite"):
            db.execute("UPDATE groups SET leader_can_invite=1 WHERE leader_can_invite=0 OR leader_can_invite IS NULL")
            db.commit()
        if not db.has_column("users", "avatar_color"):
            db.add_column("users", "avatar_color", length=16)
        if not db.has_column("users", "avatar_file"):
            db.add_column("users", "avatar_file", length=255)
        self._seed()
        self.db.commit()

    # ---- 初始化
    def _seed(self) -> None:
        for k, v in DEFAULT_SETTINGS.items():
            self.db.execute("INSERT OR IGNORE INTO settings(k,v) VALUES(?,?)", (k, v))
        # 不再自动创建「默认家庭」：新账号默认不属于任何组。
        # 老库里若已有 default 组（历史数据）保留原样，只是不再作为新用户的默认归属。
        if not self.db.execute("SELECT 1 FROM users WHERE id='admin'").fetchone():
            h, s = hash_password("admin")
            self.db.execute(
                "INSERT INTO users(id,username,pass_hash,salt,role,group_id,must_change,avatar_color,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("admin", "admin", h, s, "admin", "", 1, random_avatar_color(), now_iso(), now_iso()))
        # 老库升级：已有账号首次升级时补一个稳定的随机底色。
        for r in self.db.execute("SELECT id,avatar_color FROM users"):
            if not r["avatar_color"]:
                self.db.execute("UPDATE users SET avatar_color=? WHERE id=?",
                                (fallback_avatar_color(r["id"]), r["id"]))
        # 老库升级：按 users.group_id 补一条成员关系，已有数据不丢。
        for r in self.db.execute("SELECT id,group_id FROM users WHERE group_id IS NOT NULL"):
            if r["group_id"]:
                self.db.execute(
                    "INSERT OR IGNORE INTO memberships(user_id,group_id,share_enabled,joined_at) "
                    "VALUES(?,?,1,?)", (r["id"], r["group_id"], now_iso()))
        self.db.execute("DELETE FROM invites WHERE expires_at<?", (time.time(),))
        self.db.commit()

    # ---- 设置
    def get_setting(self, k: str, default: str = "") -> str:
        r = self.db.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        return r["v"] if r else default

    def set_setting(self, k: str, v: str) -> None:
        self.db.execute("INSERT INTO settings(k,v) VALUES(?,?) "
                        "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))
        self.db.commit()

    def all_settings(self) -> dict:
        out = dict(DEFAULT_SETTINGS)
        for r in self.db.execute("SELECT k,v FROM settings"):
            out[r["k"]] = r["v"]
        # 密码不明文回传前端。
        out["smtp_configured"] = "1" if out.get("smtp_pass") else "0"
        out.pop("smtp_pass", None)
        return out

    # ---- 用户查询
    def user(self, uid: str) -> db_mod.CompatRow | None:
        return self.db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def _avatar_dir_from(self, raw: str | None = None) -> Path:
        value = (raw if raw is not None else self.get_setting("avatar_dir", "avatars")).strip()
        path = Path(container_path_from(value) or "avatars").expanduser()
        if not path.is_absolute():
            path = Path(__file__).resolve().parent.parent / path
        return path

    def _avatar_dir(self) -> Path:
        return self._avatar_dir_from()

    def check_paths(self) -> dict:
        """部署 / 后台健康自检：列出关键路径权限与可执行的修复指引。"""
        db_file = runtime_path("HUB_DB", "/app/data/hub.sqlite", "data/hub.sqlite")
        log_file = runtime_path("HUB_LOG", "/app/dump/hub.log", "dump/hub.log")
        checks = [
            check_access("数据库文件", db_file, writable=True, file=True),
            check_access("数据目录", db_file.parent, writable=True),
            check_access("日志目录", log_file.parent, writable=True),
            check_access("状态目录", runtime_path("FP_STATE_DIR", "/app/state", "state"),
                         writable=True, may_create=True),
            check_access("端口配置文件", port_mod.port_file(), writable=True,
                         file=True, may_create=True),
            check_access("头像目录", self._avatar_dir(), writable=True, may_create=True),
            check_access("前台静态目录", runtime_path("FP_FRONTEND_DIST", "/app/frontend", "frontend/dist")),
            check_access("后台静态目录", runtime_path("FP_ADMIN_DIST", "/app/admin", "admin-frontend/dist")),
            check_access("采集器配置", runtime_path("HUB_CONFIG", "/app/config.hub.json", "config.hub.json"), file=True),
        ]
        failed = [c for c in checks if not c["ok"]]
        return {"ok": not failed, "failed": len(failed), "items": checks, "fix": PERM_FIX}

    def avatar_info(self, uid: str) -> dict | None:
        r = self.user(uid)
        if not r:
            return None
        filename = r["avatar_file"] or ""
        path = self._avatar_dir() / filename if filename else None
        return {
            "id": uid, "username": r["username"],
            "avatar_url": f"/api/v1/avatar/{uid}",
            "avatar_color": valid_avatar_color(r["avatar_color"] or fallback_avatar_color(uid)),
            "has_avatar": bool(filename and path and path.is_file()),
        }

    def avatar_path(self, uid: str) -> Path | None:
        r = self.user(uid)
        if not r or not r["avatar_file"]:
            return None
        path = self._avatar_dir() / r["avatar_file"]
        return path if path.is_file() else None

    def save_avatar(self, uid: str, ext: str, raw: bytes) -> tuple[bool, str]:
        if not self.user(uid):
            return False, "账号不存在"
        ext = (ext or "").lower().lstrip(".")
        if ext not in AVATAR_EXTS:
            return False, "仅支持 PNG / JPG / WebP / GIF 图片"
        if len(raw) > 2 * 1024 * 1024:
            return False, "头像不能超过 2 MB"
        if not valid_avatar_bytes(ext, raw):
            return False, "图片内容不合法，请重新选择"
        folder = self._avatar_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            filename = f"{uid}.{ext}"
            (folder / filename).write_bytes(raw)
            for old_ext in AVATAR_EXTS:
                if old_ext != ext:
                    (folder / f"{uid}.{old_ext}").unlink(missing_ok=True)
        except OSError as exc:
            return False, (f"{permission_hint(folder, '头像上传')}"
                           f"（{type(exc).__name__}: {exc}）")
        self.db.execute("UPDATE users SET avatar_file=?,updated_at=? WHERE id=?",
                        (filename, now_iso(), uid))
        self.db.commit()
        return True, "头像已更新"

    def clear_avatar(self, uid: str) -> tuple[bool, str]:
        if not self.user(uid):
            return False, "账号不存在"
        folder = self._avatar_dir()
        try:
            for ext in AVATAR_EXTS:
                (folder / f"{uid}.{ext}").unlink(missing_ok=True)
        except OSError as exc:
            return False, (f"{permission_hint(folder, '恢复默认头像')}"
                           f"（{type(exc).__name__}: {exc}）")
        self.db.execute("UPDATE users SET avatar_file=NULL,updated_at=? WHERE id=?",
                        (now_iso(), uid))
        self.db.commit()
        return True, "已恢复默认头像"

    def migrate_avatar_dir(self, old_raw: str, new_raw: str) -> tuple[int, str]:
        old = self._avatar_dir_from(old_raw)
        new = self._avatar_dir_from(new_raw)
        if old.resolve() == new.resolve() or not old.is_dir():
            return 0, ""
        try:
            new.mkdir(parents=True, exist_ok=True)
            moved = 0
            for src in old.iterdir():
                if not src.is_file() or src.suffix.lower().lstrip(".") not in AVATAR_EXTS:
                    continue
                dst = new / src.name
                if dst.exists():
                    continue
                shutil.copy2(src, dst)
                moved += 1
        except OSError as exc:
            return 0, (f"{permission_hint(new, '迁移头像目录')}"
                       f"（{type(exc).__name__}: {exc}）")
        return moved, ""

    def set_avatar_dir(self, raw: str) -> tuple[int, str]:
        """保存头像目录前先验证可写，权限有问题直接提示而不静默失败。"""
        new_raw = (raw or "").strip() or "avatars"
        check = check_access("头像目录", self._avatar_dir_from(new_raw),
                             writable=True, may_create=True)
        if not check["ok"]:
            return 0, check["hint"]
        old_raw = self.get_setting("avatar_dir", "avatars")
        moved, err = self.migrate_avatar_dir(old_raw, new_raw)
        if err:
            return 0, err
        self.set_setting("avatar_dir", new_raw)
        return moved, ""

    def user_public(self, uid: str) -> dict | None:
        r = self.user(uid)
        if not r:
            return None
        return {"id": r["id"], "username": r["username"], "role": r["role"],
                "group_id": r["group_id"], "disabled": bool(r["disabled"]),
                "must_change": bool(r["must_change"]),
                "created_at": r["created_at"],
                "avatar_url": f"/api/v1/avatar/{uid}",
                "avatar_color": valid_avatar_color(r["avatar_color"] or fallback_avatar_color(uid)),
                "has_avatar": bool(r["avatar_file"])}

    def list_users(self) -> list[dict]:
        out = []
        for r in self.db.execute(
                "SELECT * FROM users ORDER BY (role='admin') DESC, id"):
            info = self.avatar_info(r["id"]) or {}
            out.append({
                "id": r["id"], "username": r["username"], "role": r["role"],
                "group_id": r["group_id"], "groups": self.user_group_ids(r["id"]),
                "disabled": bool(r["disabled"]), "must_change": bool(r["must_change"]),
                "created_at": r["created_at"],
                "avatar_url": info.get("avatar_url", ""),
                "avatar_color": info.get("avatar_color", "#6366f1"),
                "has_avatar": info.get("has_avatar", False),
            })
        return out

    # ---- 组
    def list_groups(self) -> list[dict]:
        return [{"id": r["id"], "name": r["name"],
                 "leader_id": r["leader_id"] or "",
                 "leader_can_invite": bool(r["leader_can_invite"]),
                 "member_count": self.db.execute(
                     "SELECT COUNT(*) c FROM memberships WHERE group_id=?",
                     (r["id"],)).fetchone()["c"]}
                for r in self.db.execute(
                    "SELECT id,name,leader_id,leader_can_invite FROM groups ORDER BY id")]

    def create_group(self, gid: str, name: str) -> tuple[bool, str]:
        gid = (gid or "").strip().lower()
        name = (name or "").strip()
        if not ID_RE.fullmatch(gid):
            return False, "组 id 只能 2-24 位小写字母、数字或下划线"
        if not name:
            return False, "组名不能为空"
        if self.db.execute("SELECT 1 FROM groups WHERE id=?", (gid,)).fetchone():
            return False, f"组 {gid} 已存在"
        self.db.execute(
            "INSERT INTO groups(id,name,created_at,leader_can_invite) VALUES(?,?,?,1)",
            (gid, name, now_iso()))
        self.db.commit()
        return True, "已创建组"

    def delete_group(self, gid: str, move_to: str = "") -> tuple[bool, str]:
        if not self.db.execute("SELECT 1 FROM groups WHERE id=?", (gid,)).fetchone():
            return False, "组不存在"
        # 取消默认组后不能再假定 default 一定存在：挑一个真实存在的其它组承接成员与数据。
        others = [r["id"] for r in self.db.execute(
            "SELECT id FROM groups WHERE id<>?", (gid,))]
        if move_to not in others:
            move_to = others[0] if others else ""
        if not move_to:
            return False, "至少需要保留一个分组，才能把本组成员和数据迁过去"
        leader = self.db.execute("SELECT leader_id FROM groups WHERE id=?", (gid,)).fetchone()
        if leader and leader["leader_id"]:
            uid = leader["leader_id"]
            self.db.execute("UPDATE users SET role='user' WHERE id=? AND role='leader'", (uid,))
            left = self.db.execute(
                "SELECT COUNT(*) c FROM memberships WHERE user_id=? AND group_id<>?",
                (uid, gid)).fetchone()["c"]
            if not left:
                self.db.execute("UPDATE users SET group_id=? WHERE id=?", (move_to, uid))
        self.db.execute("UPDATE memberships SET group_id=? WHERE group_id=?", (move_to, gid))
        self.db.execute("UPDATE users SET group_id=? WHERE group_id=?", (move_to, gid))
        self.db.execute("UPDATE packages SET group_id=? WHERE group_id=?", (move_to, gid))
        self.db.execute("DELETE FROM join_requests WHERE group_id=?", (gid,))
        self.db.execute("DELETE FROM groups WHERE id=?", (gid,))
        self.db.commit()
        return True, "已删除组，成员与数据已移至默认组"

    def rename_group(self, gid: str, name: str) -> tuple[bool, str]:
        name = (name or "").strip()
        if not name:
            return False, "组名不能为空"
        if not self.db.execute("SELECT 1 FROM groups WHERE id=?", (gid,)).fetchone():
            return False, "组不存在"
        self.db.execute("UPDATE groups SET name=? WHERE id=?", (name, gid))
        self.db.commit()
        return True, "已改名"

    # ---- 成员关系
    def user_group_ids(self, uid: str) -> list[str]:
        return [r["group_id"] for r in self.db.execute(
            "SELECT group_id FROM memberships WHERE user_id=? ORDER BY group_id", (uid,))]

    def user_groups(self, uid: str) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT g.id,g.name,m.share_enabled,m.joined_at,g.leader_id "
            "FROM memberships m JOIN groups g ON g.id=m.group_id "
            "WHERE m.user_id=? ORDER BY g.id", (uid,))]

    def memberships(self, uid: str) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT group_id,share_enabled,joined_at FROM memberships WHERE user_id=?",
            (uid,))]

    def is_member(self, uid: str, gid: str) -> bool:
        return bool(self.db.execute(
            "SELECT 1 FROM memberships WHERE user_id=? AND group_id=?",
            (uid, gid)).fetchone())

    def add_membership(self, uid: str, gid: str, *, primary: bool = False) -> tuple[bool, str]:
        if not self.user(uid):
            return False, "账号不存在"
        if not self.db.execute("SELECT 1 FROM groups WHERE id=?", (gid,)).fetchone():
            return False, "组不存在"
        self.db.execute(
            "INSERT OR IGNORE INTO memberships(user_id,group_id,share_enabled,joined_at) "
            "VALUES(?,?,1,?)", (uid, gid, now_iso()))
        if primary:
            self.db.execute("UPDATE users SET group_id=? WHERE id=?", (gid, uid))
        self.db.commit()
        return True, "已加入"

    def remove_membership(self, uid: str, gid: str) -> tuple[bool, str]:
        g = self.db.execute("SELECT leader_id FROM groups WHERE id=?", (gid,)).fetchone()
        if not g:
            return False, "组不存在"
        if not self.is_member(uid, gid):
            return False, "你不在这个组里"
        members = self.db.execute(
            "SELECT COUNT(*) c FROM memberships WHERE group_id=?", (gid,)).fetchone()["c"]
        if g["leader_id"] == uid and members > 1:
            return False, "你是本组组长，请先把组长转让给别人再退出"
        self.db.execute("DELETE FROM memberships WHERE user_id=? AND group_id=?", (uid, gid))
        if g["leader_id"] == uid:
            self.db.execute("UPDATE groups SET leader_id=NULL WHERE id=?", (gid,))
            self.db.execute("UPDATE users SET role='user' WHERE id=? AND role='leader'", (uid,))
        u = self.user(uid)
        if u and u["group_id"] == gid:
            other = self.db.execute(
                "SELECT group_id FROM memberships WHERE user_id=? ORDER BY group_id LIMIT 1",
                (uid,)).fetchone()
            self.db.execute("UPDATE users SET group_id=? WHERE id=?",
                            (other["group_id"] if other else "", uid))
        # 取件记录保留，只是不再对该成员可见。
        self.db.commit()
        return True, "已退出该组，取件记录已保留"

    def kick_member(self, actor_id: str, uid: str, gid: str) -> tuple[bool, str]:
        """组长/管理员剔除组员：解除成员关系，取件记录移回个人空间（不删除）。"""
        if not self.can_manage_group(actor_id, gid):
            return False, "只有组长或管理员能剔除组员"
        if uid == actor_id:
            return False, "不能剔除自己"
        target = self.user(uid)
        if not target:
            return False, "账号不存在"
        if target["role"] in ("admin", "leader"):
            return False, "不能剔除管理员或组长"
        if not self.is_member(uid, gid):
            return False, "对方不在这个组里"
        ok, msg = self.remove_membership(uid, gid)
        if not ok:
            return False, msg
        # 数据保留：原本属于本组的取件记录转回被剔除者的个人空间，
        # 组内看板不再显示；本人仍可在自己的个人空间看到历史记录。
        own = self_gid(uid)
        self.db.execute("UPDATE packages SET group_id=? WHERE group_id=? AND owner_id=?",
                        (own, gid, uid))
        self.db.commit()
        return True, f"已将 {target['username'] or uid} 移出本组，取件记录已保留在个人空间"

    def set_share(self, uid: str, gid: str, enabled: bool) -> tuple[bool, str]:
        if not self.is_member(uid, gid):
            return False, "你不在这个组里"
        self.db.execute("UPDATE memberships SET share_enabled=? WHERE user_id=? AND group_id=?",
                        (1 if enabled else 0, uid, gid))
        self.db.commit()
        return True, "共享设置已保存"

    # ---- 邀请码
    def _new_code(self) -> str:
        return secrets.token_hex(4).upper()

    def create_invite(self, kind: str, gid: str, creator: str) -> tuple[dict | None, str]:
        """群邀请码绑定某组、群方发起；个人邀请码只绑定本人、无需入组、群方用来拉人。"""
        if kind not in ("group", "personal"):
            return None, "邀请码类型不正确"
        u = self.user(creator)
        if not u:
            return None, "账号不存在"
        if kind == "group":
            if not gid:
                return None, "请先选择要邀请的家庭组"
            if u["role"] != "admin" and not self.is_member(creator, gid):
                return None, "你不在这个组里"
            g = self.db.execute(
                "SELECT leader_id FROM groups WHERE id=?", (gid,)).fetchone()
            if not (u["role"] == "admin" or (g and g["leader_id"] == creator)):
                return None, "只有组长或管理员能生成群邀请码"
        else:
            # 个人邀请码：任何人（哪怕没入组）都能生成，代表「别人凭此码可拉我入群」。
            # 目标群由拉人的群方在发起时选择，最终还需要本人确认。
            gid = ""
        now = time.time()
        self.db.execute(
            "DELETE FROM invites WHERE kind=? AND creator_id=?", (kind, creator))
        code = self._new_code()
        while self.db.execute("SELECT 1 FROM invites WHERE code=?", (code,)).fetchone():
            code = self._new_code()
        self.db.execute(
            "INSERT INTO invites(code,kind,group_id,creator_id,created_at,expires_at) "
            "VALUES(?,?,?,?,?,?)", (code, kind, gid, creator, now, now + INVITE_TTL))
        self.db.commit()
        return {"code": code, "kind": kind, "group_id": gid,
                "expires_at": now + INVITE_TTL, "ttl": INVITE_TTL}, ""

    def list_invites(self, uid: str) -> list[dict]:
        now = time.time()
        rows = self.db.execute(
            "SELECT * FROM invites WHERE creator_id=? AND expires_at>? ORDER BY expires_at",
            (uid, now)).fetchall()
        out = []
        for r in rows:
            # 个人邀请码不绑定群组， creator 本人即可见；群邀请码仍需在组内。
            if r["kind"] != "personal" and not self.is_member(uid, r["group_id"]):
                continue
            out.append({"code": r["code"], "kind": r["kind"], "group_id": r["group_id"],
                        "expires_at": r["expires_at"],
                        "seconds_left": max(0, int(r["expires_at"] - now))})
        return out

    def join_invite(self, code: str, uid: str) -> tuple[str | None, str]:
        code = (code or "").strip().upper()
        r = self.db.execute("SELECT * FROM invites WHERE code=?", (code,)).fetchone()
        if not r or r["expires_at"] < time.time():
            return None, "邀请码不存在或已过期（15 分钟有效）"
        u = self.user(uid)
        if not u:
            return None, "账号不存在"
        gid = r["group_id"]
        self.add_membership(uid, gid, primary=not self.user_group_ids(uid))
        g = self.db.execute("SELECT name,leader_id FROM groups WHERE id=?", (gid,)).fetchone()
        msg = f"已加入「{g['name'] if g else gid}」" if g else "已加入"
        # 个人邀请码：受邀者是组内第二人，邀请人自动晋升为组长。
        if r["kind"] == "personal" and g and not g["leader_id"]:
            inviter = self.user(r["creator_id"])
            if inviter and inviter["role"] == "user":
                self.db.execute("UPDATE groups SET leader_id=? WHERE id=?",
                                (inviter["id"], gid))
                self.db.execute("UPDATE users SET role='leader' WHERE id=?", (inviter["id"],))
                msg += "，邀请人已自动成为组长"
        self.db.execute("DELETE FROM invites WHERE code=?", (code,))
        self.db.commit()
        return gid, msg

    # ---- 入群申请 / 双向确认
    def request_join(self, code: str, uid: str, target_gid: str = "") -> tuple[dict | None, str]:
        """凭邀请码发起入群申请，不直接入组。

        - 群邀请码：本人申请加入该群，等待群方确认（kind=apply）。
        - 个人邀请码：群方用它拉人，target_gid 指定目标群，等待被拉者本人确认（kind=invite）。
        """
        code = (code or "").strip().upper()
        r = self.db.execute("SELECT * FROM invites WHERE code=?", (code,)).fetchone()
        if not r or r["expires_at"] < time.time():
            return None, "邀请码不存在或已过期（15 分钟有效）"
        u = self.user(uid)
        if not u:
            return None, "账号不存在"
        if r["kind"] == "group":
            gid = r["group_id"]
            if not self.db.execute("SELECT 1 FROM groups WHERE id=?", (gid,)).fetchone():
                return None, "邀请码对应的群组已不存在"
            if self.is_member(uid, gid):
                return None, "你已经在这个组里了"
            kind, applicant, sponsor = "apply", uid, uid
        else:
            # 个人邀请码：拉人方必须属于目标群，被拉的是邀请码主人。
            gid = (target_gid or "").strip()
            if not gid:
                return None, "请先选择要邀请对方加入的群组"
            if not self.is_member(uid, gid):
                return None, "你不在这个组里，不能拉人入组"
            applicant = r["creator_id"]
            if applicant == uid:
                return None, "不能用自己的个人邀请码拉自己"
            if self.is_member(applicant, gid):
                return None, "对方已经在这个组里了"
            kind, sponsor = "invite", uid
        dup = self.db.execute(
            "SELECT 1 FROM join_requests WHERE kind=? AND group_id=? AND applicant_id=? "
            "AND sponsor_id=? AND status='pending'",
            (kind, gid, applicant, sponsor)).fetchone()
        if dup:
            return None, "已有相同申请等待确认，请勿重复提交"
        cur = self.db.execute(
            "INSERT INTO join_requests(kind,group_id,applicant_id,sponsor_id,status,created_at) "
            "VALUES(?,?,?,?,?,?)", (kind, gid, applicant, sponsor, "pending", now_iso()))
        self.db.commit()
        g = self.db.execute("SELECT name FROM groups WHERE id=?", (gid,)).fetchone()
        return {"id": cur.lastrowid, "kind": kind, "group_id": gid,
                "group_name": g["name"] if g else gid,
                "applicant_id": applicant, "sponsor_id": sponsor,
                "status": "pending"}, "申请已提交，等待确认"

    def list_join_requests(self, uid: str) -> dict:
        """返回待我确认的申请与我发起的申请。"""
        rows = self.db.execute(
            "SELECT * FROM join_requests WHERE status='pending' ORDER BY id DESC").fetchall()
        incoming, outgoing = [], []
        for r in rows:
            group = self.db.execute("SELECT name FROM groups WHERE id=?", (r["group_id"],)).fetchone()
            applicant = self.user(r["applicant_id"])
            sponsor = self.user(r["sponsor_id"])
            item = {
                "id": r["id"], "kind": r["kind"], "group_id": r["group_id"],
                "group_name": group["name"] if group else r["group_id"],
                "applicant_id": r["applicant_id"],
                "applicant_name": applicant["username"] if applicant else r["applicant_id"],
                "sponsor_id": r["sponsor_id"],
                "sponsor_name": sponsor["username"] if sponsor else r["sponsor_id"],
                "created_at": r["created_at"], "status": r["status"],
            }
            if r["kind"] == "apply":
                # 申请入群：群内成员或管理员可决定是否放行。
                can_confirm = self.is_member(uid, r["group_id"])
                item["text"] = f"{item['applicant_name']} 申请加入「{item['group_name']}」"
            else:
                # 拉人入群：只有被拉者本人能决定是否接受。
                can_confirm = uid == r["applicant_id"]
                item["text"] = f"{item['sponsor_name']} 邀请你加入「{item['group_name']}」"
            if can_confirm:
                item["direction"] = "in"
                incoming.append(item)
            elif uid in (r["applicant_id"], r["sponsor_id"]):
                item["direction"] = "out"
                outgoing.append(item)
        return {"incoming": incoming, "outgoing": outgoing}

    def resolve_join_request(self, req_id, uid: str, accept: bool) -> tuple[bool, str]:
        try:
            rid = int(req_id)
        except (TypeError, ValueError):
            return False, "申请编号不正确"
        r = self.db.execute("SELECT * FROM join_requests WHERE id=?", (rid,)).fetchone()
        if not r or r["status"] != "pending":
            return False, "申请不存在或已处理"
        if r["kind"] == "apply":
            if not self.is_member(uid, r["group_id"]):
                return False, "只有该群成员能确认入群申请"
        elif uid != r["applicant_id"]:
            return False, "只有被邀请者本人能确认是否加入"
        if not accept:
            self.db.execute("UPDATE join_requests SET status='rejected',resolved_at=? WHERE id=?",
                            (now_iso(), rid))
            self.db.commit()
            return True, "已拒绝该申请"
        ok, msg = self.add_membership(r["applicant_id"], r["group_id"],
                                      primary=not self.user_group_ids(r["applicant_id"]))
        if not ok:
            return False, msg
        self.db.execute("UPDATE join_requests SET status='accepted',resolved_at=? WHERE id=?",
                        (now_iso(), rid))
        self.db.commit()
        g = self.db.execute("SELECT name FROM groups WHERE id=?", (r["group_id"],)).fetchone()
        return True, f"已加入「{g['name'] if g else r['group_id']}」"

    def create_group_for_user(self, uid: str, gid: str, name: str) -> tuple[bool, str]:
        """个人创建群组，创建者自动成为该组组长。"""
        u = self.user(uid)
        if not u:
            return False, "账号不存在"
        ok, msg = self.create_group(gid, name)
        if not ok:
            return False, msg
        gid = (gid or "").strip().lower()
        self.db.execute("UPDATE groups SET leader_id=? WHERE id=?", (uid, gid))
        self.add_membership(uid, gid, primary=not self.user_group_ids(uid))
        if u["role"] == "user":
            self.db.execute("UPDATE users SET role='leader' WHERE id=?", (uid,))
        self.db.commit()
        return True, "群组已创建，你已成为组长"

    # ---- 组长
    def set_group_leader(self, gid: str, uid: str) -> tuple[bool, str]:
        g = self.db.execute("SELECT * FROM groups WHERE id=?", (gid,)).fetchone()
        if not g:
            return False, "组不存在"
        if uid:
            u = self.user(uid)
            if not u:
                return False, "账号不存在"
            if not self.is_member(uid, gid):
                return False, "组长必须属于本组"
            if u["role"] == "admin":
                return False, "管理员不能兼任组长"
        old = g["leader_id"]
        if old and old != uid:
            self.db.execute("UPDATE users SET role='user',updated_at=? "
                            "WHERE id=? AND role='leader'", (now_iso(), old))
        self.db.execute("UPDATE groups SET leader_id=? WHERE id=?", (uid or None, gid))
        if uid:
            self.db.execute("UPDATE users SET role='leader',updated_at=? WHERE id=?",
                            (now_iso(), uid))
        self.db.commit()
        return True, "已撤销组长" if not uid else "已设为组长"

    def transfer_leader(self, gid: str, from_uid: str, to_uid: str) -> tuple[bool, str]:
        g = self.db.execute("SELECT leader_id FROM groups WHERE id=?", (gid,)).fetchone()
        if not g or g["leader_id"] != from_uid:
            return False, "只有现任组长能转让"
        to_uid = (to_uid or "").strip().lower()
        # 关键：空目标不能走 set_group_leader，否则会被当成「撤销组长」，
        # 导致现任组长权限被清空（用户转让时候选列表为空就会触发）。
        if not to_uid:
            return False, "请先选择要接任的组员"
        if to_uid == from_uid:
            return False, "不能转让给自己"
        if not self.is_member(to_uid, gid):
            return False, "接任人必须已是本组成员"
        target = self.user(to_uid)
        if not target or target["role"] == "admin":
            return False, "管理员不能兼任组长"
        return self.set_group_leader(gid, to_uid)

    def set_group_invite(self, gid: str, enabled: bool) -> tuple[bool, str]:
        if not self.db.execute("SELECT 1 FROM groups WHERE id=?", (gid,)).fetchone():
            return False, "组不存在"
        self.db.execute("UPDATE groups SET leader_can_invite=? WHERE id=?",
                        (1 if enabled else 0, gid))
        self.db.commit()
        return True, "权限已更新"

    def group_members(self, gid: str) -> list[dict]:
        return [{"id": r["id"], "username": r["username"], "role": r["role"],
                 "share_enabled": bool(r["share_enabled"]),
                 "disabled": bool(r["disabled"])}
                for r in self.db.execute(
                    "SELECT u.id,u.username,u.role,u.disabled,m.share_enabled "
                    "FROM memberships m JOIN users u ON u.id=m.user_id "
                    "WHERE m.group_id=? ORDER BY (u.role='leader') DESC,u.id", (gid,))]

    def can_manage_members(self, user: db_mod.CompatRow) -> bool:
        """组长默认即可管理本组成员，不再依赖管理员侧的「组员管理」开关。

        多组场景下，只要用户在任意一个组里是组长，就具备成员管理能力；
        具体到某组的操作仍由 can_manage_group(uid, gid) 校验该组 leader_id。
        """
        if user["role"] != "leader":
            return False
        return bool(self.db.execute(
            "SELECT 1 FROM groups WHERE leader_id=? LIMIT 1", (user["id"],)).fetchone())

    def can_manage_group(self, uid: str, gid: str) -> bool:
        u = self.user(uid)
        if not u:
            return False
        if u["role"] == "admin":
            return True
        g = self.db.execute("SELECT leader_id FROM groups WHERE id=?", (gid,)).fetchone()
        return bool(g and g["leader_id"] == uid)

    # ---- 留言
    def add_note(self, gid: str, from_id: str, to_id: str, text: str) -> tuple[bool, str, int | None]:
        text = (text or "").strip()
        if not text:
            return False, "留言不能为空"
        if len(text) > 500:
            return False, "留言最多 500 字"
        if to_id and not self.is_member(to_id, gid):
            return False, "接收人不在本组"
        cur = self.db.execute(
            "INSERT INTO notes(group_id,from_id,to_id,text,created_at) VALUES(?,?,?,?,?)",
            (gid, from_id, to_id or None, text, now_iso()))
        self.db.commit()
        try:
            note_id = int(cur.lastrowid)
        except Exception:
            note_id = None
        return True, "留言已发送", note_id

    @staticmethod
    def _note_group_filter(gid: str | None) -> tuple[str, list[str]]:
        """支持单组或逗号分隔的多组查看范围，全部走参数绑定。"""
        if not gid:
            return "", []
        ids = [x.strip() for x in str(gid).split(",") if x.strip()][:50]
        if not ids:
            return "", []
        return f"WHERE n.group_id IN ({','.join('?' for _ in ids)}) ", ids

    def _note_rows(self, gid: str | None = None) -> list[dict]:
        """留言统一查询：带发送人、接收人、组名，不做权限 / 搜索过滤。"""
        # LEFT JOIN users：登录过期等系统留言的 from_id 是虚拟的 'system'，
        # 用内连接会把这条提醒整条过滤掉，用户在「留言」页永远看不到。
        sql = ("SELECT n.*,COALESCE(u.username,'系统通知') from_name,"
               "t.username to_name,g.name group_name "
               "FROM notes n LEFT JOIN users u ON u.id=n.from_id "
               "LEFT JOIN users t ON t.id=n.to_id "
               "LEFT JOIN groups g ON g.id=n.group_id ")
        where, params = self._note_group_filter(gid)
        sql += where + "ORDER BY n.id DESC"
        return list(self.db.execute(sql, params))

    def _user_notes_all(self, uid: str, gid: str | None = None, q: str = "") -> list[dict]:
        """当前用户可见范围内的全部留言（含已清除显示），带已读 / 隐藏标记。"""
        read_ids = {int(r["note_id"]) for r in self.db.execute(
            "SELECT note_id FROM note_reads WHERE user_id=?", (uid,))}
        hidden_ids = {int(r["note_id"]) for r in self.db.execute(
            "SELECT note_id FROM note_hides WHERE user_id=?", (uid,))}
        viewer = self.user(uid)
        needle = (q or "").strip().lower()
        rows: list[dict] = []
        for r in self._note_rows(gid):
            # 只看自己能收到的留言；管理员可看全部组，但发给指定人的仍按收件人过滤。
            if r["to_id"] and r["to_id"] != uid and viewer["role"] != "admin":
                continue
            if viewer["role"] != "admin" and not self.is_member(uid, r["group_id"]):
                continue
            if needle:
                haystack = " ".join(str(r[k] or "") for k in
                                    ("text", "from_name", "to_name", "group_name")).lower()
                if needle not in haystack:
                    continue
            legacy = uid in [x.strip() for x in (r["read_by"] or "").split(",") if x.strip()]
            rows.append({
                "id": r["id"], "group_id": r["group_id"],
                "from": r["from_name"], "from_id": r["from_id"],
                "to": r["to_name"], "to_id": r["to_id"],
                "group_name": r["group_name"], "text": r["text"],
                "created_at": r["created_at"], "mine": r["from_id"] == uid,
                "read": bool(r["from_id"] == uid or r["id"] in read_ids or legacy),
                "hidden": r["id"] in hidden_ids,
            })
        return rows

    def notes_for_user(self, uid: str, gid: str | None = None, limit: int = 100,
                       offset: int = 0, q: str = "") -> dict:
        """成员可见留言：搜索、分页、未读数，并排除该成员已清除显示的记录。

        清除显示只写 note_hides，不删除 notes；管理员仍可在后台查到原始记录。
        """
        all_rows = self._user_notes_all(uid, gid, q)
        visible = [n for n in all_rows if not n["hidden"]]
        start = max(0, int(offset or 0))
        size = max(1, min(200, int(limit or 100)))
        return {
            "notes": visible[start:start + size],
            "total": len(visible),
            "unread_count": sum(1 for n in visible if not n["read"]),
            "hidden_total": sum(1 for n in all_rows if n["hidden"]),
        }

    def hide_notes(self, uid: str, ids: list[int], hidden: bool = True) -> int:
        """按用户清除 / 恢复留言显示，只写 note_hides，不删除留言本体。"""
        try:
            note_ids = [int(x) for x in ids if str(x).isdigit()][:500]
        except (TypeError, ValueError):
            return 0
        if not note_ids:
            return 0
        marks = ",".join("?" for _ in note_ids)
        rows = self.db.execute(
            f"SELECT id,group_id,to_id FROM notes WHERE id IN ({marks})", note_ids)
        viewer = self.user(uid)
        allowed: list[int] = []
        for r in rows:
            if r["to_id"] and r["to_id"] != uid and viewer["role"] != "admin":
                continue
            if viewer["role"] != "admin" and not self.is_member(uid, r["group_id"]):
                continue
            allowed.append(int(r["id"]))
        for note_id in allowed:
            if hidden:
                self.db.execute(
                    "INSERT OR IGNORE INTO note_hides(note_id,user_id,hidden_at) VALUES(?,?,?)",
                    (note_id, uid, now_iso()))
            else:
                self.db.execute(
                    "DELETE FROM note_hides WHERE note_id=? AND user_id=?", (note_id, uid))
        self.db.commit()
        return len(allowed)

    def hide_all_notes(self, uid: str, gid: str | None = None) -> int:
        """清除当前查看范围内全部留言的显示，记录仍在数据库中。"""
        total = 0
        while True:
            result = self.notes_for_user(uid, gid, limit=200, offset=0)
            ids = [n["id"] for n in result["notes"]]
            if not ids:
                break
            hidden = self.hide_notes(uid, ids, hidden=True)
            if not hidden:
                break
            total += hidden
        return total

    def admin_notes(self, gid: str | None = None, q: str = "",
                    limit: int = 100, offset: int = 0) -> dict:
        """管理员查询全部留言（含被成员清除显示的），带搜索与分页。"""
        needle = (q or "").strip().lower()
        rows = self._note_rows(gid)
        read_by: dict[int, list[str]] = {}
        for r in self.db.execute(
                "SELECT rr.note_id,u.username FROM note_reads rr "
                "JOIN users u ON u.id=rr.user_id"):
            read_by.setdefault(int(r["note_id"]), []).append(r["username"])
        hidden_by: dict[int, list[str]] = {}
        for r in self.db.execute(
                "SELECT h.note_id,u.username FROM note_hides h "
                "JOIN users u ON u.id=h.user_id"):
            hidden_by.setdefault(int(r["note_id"]), []).append(r["username"])
        notes: list[dict] = []
        for r in rows:
            if needle:
                haystack = " ".join(str(r[k] or "") for k in
                                    ("text", "from_name", "to_name", "group_name")).lower()
                if needle not in haystack:
                    continue
            note_id = int(r["id"])
            notes.append({
                "id": note_id, "group_id": r["group_id"],
                "group_name": r["group_name"], "from": r["from_name"],
                "from_id": r["from_id"], "to": r["to_name"], "to_id": r["to_id"],
                "text": r["text"], "created_at": r["created_at"],
                "read_by": read_by.get(note_id, []),
                "hidden_by": hidden_by.get(note_id, []),
            })
        start = max(0, int(offset or 0))
        size = max(1, min(200, int(limit or 100)))
        return {
            "notes": notes[start:start + size],
            "total": len(notes),
            "hidden_total": sum(1 for n in notes if n["hidden_by"]),
        }

    def mark_note_read(self, uid: str, note_id: int) -> tuple[bool, str]:
        note = self.db.execute("SELECT group_id,from_id,to_id,read_by FROM notes WHERE id=?",
                               (note_id,)).fetchone()
        if not note:
            return False, "留言不存在"
        if note["from_id"] == uid:
            return True, "自己的留言无需标记"
        viewer = self.user(uid)
        if viewer["role"] != "admin" and note["to_id"] and note["to_id"] != uid:
            return False, "无权标记这条留言"
        if viewer["role"] != "admin" and not self.is_member(uid, note["group_id"]):
            return False, "无权标记这条留言"
        self.db.execute(
            "INSERT OR IGNORE INTO note_reads(note_id,user_id,read_at) VALUES(?,?,?)",
            (note_id, uid, now_iso()))
        # 兼容旧库的 read_by 字段，避免升级后所有历史留言重新变回未读。
        existing = [x for x in (note["read_by"] or "").split(",") if x]
        if uid not in existing:
            existing.append(uid)
            self.db.execute("UPDATE notes SET read_by=? WHERE id=?",
                            (",".join(existing), note_id))
        self.db.commit()
        return True, "已标记为已读"

    def mark_all_notes_read(self, uid: str, gid: str | None = None, q: str = "") -> int:
        """把当前搜索 / 查看范围内未读且未清除显示的留言全部标为已读。"""
        count = 0
        for n in self._user_notes_all(uid, gid, q):
            if n["hidden"] or n["mine"] or n["read"]:
                continue
            ok, _ = self.mark_note_read(uid, n["id"])
            if ok:
                count += 1
        return count

    # ---- 提醒偏好
    def notify_prefs(self, uid: str) -> dict:
        r = self.db.execute("SELECT channels FROM notify_prefs WHERE user_id=?", (uid,)).fetchone()
        base = {k: {"enabled": False, "target": ""} for k in CHANNEL_IDS}
        base["overdue_only"] = True
        if not r:
            return base
        try:
            saved = json.loads(r["channels"])
            for k in CHANNEL_IDS:
                if isinstance(saved.get(k), dict):
                    base[k].update(saved[k])
            if "overdue_only" in saved:
                base["overdue_only"] = bool(saved["overdue_only"])
        except Exception:
            pass
        return base

    def set_notify_prefs(self, uid: str, channels: dict) -> tuple[bool, str]:
        prefs = self.notify_prefs(uid)
        for k in CHANNEL_IDS:
            v = channels.get(k)
            if isinstance(v, dict):
                prefs[k]["enabled"] = bool(v.get("enabled"))
                prefs[k]["target"] = str(v.get("target") or "").strip()
        if "overdue_only" in channels:
            prefs["overdue_only"] = bool(channels["overdue_only"])
        for k in CHANNEL_IDS:
            if prefs[k]["enabled"] and not prefs[k]["target"]:
                return False, f"{CHANNEL_LABELS[k]}不能为空"
        # 输入长度上限，避免超长字符串 / 注入内容落库。
        for k in CHANNEL_IDS:
            if len(prefs[k]["target"]) > 500:
                return False, f"{CHANNEL_LABELS[k]}过长"
        self.db.execute(
            "INSERT INTO notify_prefs(user_id,channels) VALUES(?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET channels=excluded.channels",
            (uid, json.dumps(prefs, ensure_ascii=False)))
        self.db.commit()
        return True, "提醒设置已保存"

    def users_with_notify(self, channel: str) -> list[dict]:
        out = []
        for r in self.db.execute("SELECT user_id,channels FROM notify_prefs"):
            try:
                p = json.loads(r["channels"])
            except Exception:
                continue
            c = p.get(channel) or {}
            if c.get("enabled") and c.get("target"):
                out.append({"id": r["user_id"], "target": c["target"],
                            "overdue_only": bool(p.get("overdue_only", True))})
        return out

    # ---- 用户增删改
    def create_user(self, uid: str, username: str, password: str,
                    role: str, group_id: str) -> tuple[bool, str]:
        uid = (uid or "").strip().lower()
        username = (username or "").strip()
        if not ID_RE.fullmatch(uid):
            return False, "账号 id 只能 2-24 位小写字母、数字或下划线"
        if not username:
            return False, "用户名不能为空"
        if role not in ("admin", "leader", "user"):
            return False, "角色只能是 admin、leader 或 user"
        if not password or len(password) < 6:
            return False, "密码至少 6 位"
        if self.user(uid):
            return False, f"账号 {uid} 已存在"
        # 组可以为空：注册的新成员默认没有家庭组，只有管理员在后台指定时才落组。
        group_id = (group_id or "").strip()
        if group_id and not self.db.execute(
                "SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone():
            return False, f"组 {group_id} 不存在"
        h, s = hash_password(password)
        self.db.execute(
            "INSERT INTO users(id,username,pass_hash,salt,role,group_id,avatar_color,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (uid, username, h, s, role, group_id, random_avatar_color(), now_iso(), now_iso()))
        if group_id:
            self.add_membership(uid, group_id)
        self.db.commit()
        return True, "已创建账号"

    def update_user(self, uid: str, **fields) -> tuple[bool, str]:
        u = self.user(uid)
        if not u:
            return False, "账号不存在"
        allowed = {"username", "role", "group_id", "disabled", "must_change"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "username" and not (v or "").strip():
                return False, "用户名不能为空"
            if k == "role" and v not in ("admin", "leader", "user"):
                return False, "角色只能是 admin、leader 或 user"
            if k == "group_id":
                v = (v or "").strip()
                if v and not self.db.execute(
                        "SELECT 1 FROM groups WHERE id=?", (v,)).fetchone():
                    return False, f"组 {v} 不存在"
            if k in ("disabled", "must_change"):
                v = 1 if v else 0
            sets.append(f"{k}=?")
            vals.append(v)
            if k == "group_id" and v:
                self.add_membership(uid, v)
        if not sets:
            return True, "未变化"
        sets.append("updated_at=?")
        vals.append(now_iso())
        vals.append(uid)
        self.db.execute(f"UPDATE users SET {','.join(sets)} WHERE id=?", vals)
        self.db.commit()
        return True, "已保存"

    def set_password(self, uid: str, new_password: str,
                     must_change: bool = False) -> tuple[bool, str]:
        if not self.user(uid):
            return False, "账号不存在"
        if not new_password or len(new_password) < 6:
            return False, "密码至少 6 位"
        h, s = hash_password(new_password)
        self.db.execute(
            "UPDATE users SET pass_hash=?,salt=?,must_change=?,updated_at=? WHERE id=?",
            (h, s, 1 if must_change else 0, now_iso(), uid))
        self.db.commit()
        return True, "密码已修改"

    def change_password(self, uid: str, old: str, new: str) -> tuple[bool, str]:
        u = self.user(uid)
        if not u:
            return False, "账号不存在"
        if not verify_password(old or "", u["pass_hash"], u["salt"]):
            return False, "原密码不对"
        return self.set_password(uid, new)

    def delete_user(self, uid: str, deep: bool = False) -> tuple[bool, str]:
        if uid == "admin":
            return False, "默认管理员不能删除"
        if not self.user(uid):
            return False, "账号不存在"
        u = self.user(uid)
        label = u["username"]
        self.db.execute("UPDATE groups SET leader_id=NULL WHERE leader_id=?", (uid,))
        self.db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        self.db.execute("DELETE FROM memberships WHERE user_id=?", (uid,))
        self.db.execute("DELETE FROM invites WHERE creator_id=?", (uid,))
        self.db.execute("DELETE FROM join_requests WHERE applicant_id=? OR sponsor_id=?",
                        (uid, uid))
        self.db.execute("DELETE FROM notify_prefs WHERE user_id=?", (uid,))
        self.db.execute("DELETE FROM notes WHERE from_id=? OR to_id=?", (uid, uid))
        if deep:
            # 本人申请销户：取件数据彻底删除（与「退群保留数据」不同）
            for table, col in (("packages", "owner_id"), ("packages", "owner")):
                try:
                    self.db.execute(f"DELETE FROM {table} WHERE {col}=?", (uid,))
                    if col == "owner":
                        self.db.execute("DELETE FROM packages WHERE owner=?", (label,))
                except db_mod.DatabaseError:
                    pass
        self.db.execute("DELETE FROM users WHERE id=?", (uid,))
        self.db.commit()
        return True, "账号已彻底删除" if deep else "已删除账号"

    # ---- 会话
    def login(self, uid: str, password: str) -> tuple[str | None, str]:
        u = self.user(uid)
        if not u:
            return None, "账号或密码不对"
        if u["disabled"]:
            return None, "账号已被停用"
        if not verify_password(password or "", u["pass_hash"], u["salt"]):
            return None, "账号或密码不对"
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.db.execute("INSERT INTO sessions(token,user_id,created,last_seen) VALUES(?,?,?,?)",
                        (token, uid, now, now))
        self.db.commit()
        return token, "登录成功"

    def logout(self, token: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE token=?", (token,))
        self.db.commit()

    def session_user(self, token: str) -> db_mod.CompatRow | None:
        if not token:
            return None
        r = self.db.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
            (token,)).fetchone()
        if not r or r["disabled"]:
            return None
        self.db.execute("UPDATE sessions SET last_seen=? WHERE token=?", (time.time(), token))
        self.db.commit()
        return r

    def purge_expired(self, days: int = 30) -> None:
        cutoff = time.time() - days * 86400
        self.db.execute("DELETE FROM sessions WHERE last_seen<?", (cutoff,))
        self.db.execute("DELETE FROM invites WHERE expires_at<?", (time.time(),))
        self.db.commit()

    # ---- 可见组与权限
    def visible_groups(self, user: db_mod.CompatRow) -> list[str]:
        if user["role"] == "admin":
            raw = (self.get_setting("admin_view_groups") or "").strip()
            if not raw:
                return [r["id"] for r in self.db.execute("SELECT id FROM groups")]
            return [x.strip() for x in raw.split(",") if x.strip()]
        # 没加入任何家庭组也有自己的个人空间，能看到本人上报的取件码。
        groups = self.user_group_ids(user["id"])
        own = self_gid(user["id"])
        return groups + [own] if own not in groups else groups

    def can_view_package(self, user: db_mod.CompatRow, group_id: str | None) -> bool:
        if user["role"] == "admin" and not (self.get_setting("admin_view_groups") or "").strip():
            return True
        return group_id in self.visible_groups(user)
