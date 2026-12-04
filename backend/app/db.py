"""统一关系库接入层。

业务代码继续沿用 sqlite3 风格的调用方式：

    db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    db.commit()
    row["username"] / row[0] / dict(row)

底层由 SQLAlchemy 负责连接、池化和方言；本模块负责补齐业务里用到的
SQLite 语法差异：

  * ``?`` 占位符 → SQLAlchemy 命名参数
  * ``PRAGMA table_info`` → 方言无关的 schema 检查
  * ``INSERT OR IGNORE`` / ``INSERT OR REPLACE`` / ``ON CONFLICT`` → 各库 upsert
  * ``LIMIT`` → SQL Server ``TOP`` / Oracle ``FETCH FIRST``
  * ``ORDER BY col IS NULL``、布尔排序表达式 → 通用 ``CASE WHEN``
  * DDL（含自增主键、索引）按方言生成

支持：SQLite、PostgreSQL、MySQL/MariaDB、SQL Server、Oracle。
默认仍是 SQLite，不改变现有飞牛部署。
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.engine import Connection, Engine, make_url
    from sqlalchemy.exc import (
        InterfaceError,
        OperationalError,
        SQLAlchemyError,
    )
except ImportError as exc:  # pragma: no cover - 只在未安装依赖时触发
    raise RuntimeError(
        "数据库层需要 SQLAlchemy 2.x。请在容器中执行 "
        "pip install 'sqlalchemy>=2.0,<3'，或更新 backend/requirements.txt。"
    ) from exc


DatabaseError = SQLAlchemyError

SUPPORTED_BACKENDS = ("sqlite", "postgresql", "mysql", "mssql", "oracle")

# 无 ``+driver`` 的 URL 补全为项目推荐驱动。
DEFAULT_DRIVERS = {
    "sqlite": "sqlite",
    "postgres": "postgresql+psycopg",
    "postgresql": "postgresql+psycopg",
    "psycopg": "postgresql+psycopg",
    "mysql": "mysql+pymysql",
    "mariadb": "mysql+pymysql",
    "pymysql": "mysql+pymysql",
    "mssql": "mssql+pymssql",
    "sqlserver": "mssql+pymssql",
    "pymssql": "mssql+pymssql",
    "pyodbc": "mssql+pyodbc",
    "oracle": "oracle+oracledb",
    "oracledb": "oracle+oracledb",
}

DRIVER_HINTS = {
    "postgresql": "psycopg[binary]",
    "mysql": "pymysql",
    "mssql": "pymssql（默认）或 pyodbc",
    "oracle": "oracledb",
}


# ---------------------------------------------------------------- 行 / 结果兼容
class CompatRow:
    """同时支持 sqlite3.Row 风格的按下标、按列名访问和 dict(row)。"""

    __slots__ = ("_values", "_keys")

    def __init__(self, values: Sequence[Any], keys: Sequence[str]):
        self._values = tuple(values)
        self._keys = tuple(keys)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._values[key]
        try:
            idx = self._keys.index(key)
        except ValueError:
            raise KeyError(key) from None
        return self._values[idx]

    def keys(self) -> tuple[str, ...]:
        return self._keys

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"CompatRow({dict(zip(self._keys, self._values))!r})"


class CompatResult:
    """包装 SQLAlchemy CursorResult，提供 fetchone/fetchall/迭代。"""

    def __init__(self, result: Any = None, rows: Sequence[Sequence[Any]] | None = None,
                 keys: Sequence[str] | None = None):
        self._result = result
        self._rows = list(rows or [])
        self._keys = tuple(keys or ())
        if result is not None:
            try:
                self._keys = tuple(result.keys())
            except (AttributeError, SQLAlchemyError):
                pass

    def _wrap(self, raw) -> CompatRow | None:
        if raw is None:
            return None
        return CompatRow(tuple(raw), self._keys)

    def fetchone(self) -> CompatRow | None:
        if self._result is None:
            return self._wrap(self._rows.pop(0) if self._rows else None)
        return self._wrap(self._result.fetchone())

    def fetchall(self) -> list[CompatRow]:
        if self._result is None:
            return [self._wrap(r) for r in self._rows]
        return [self._wrap(r) for r in self._result.fetchall()]

    def __iter__(self):
        if self._result is None:
            return iter(self.fetchall())
        return (self._wrap(r) for r in self._result)

    @property
    def rowcount(self) -> int:
        return int(getattr(self._result, "rowcount", -1) or 0)

    @property
    def lastrowid(self) -> Any:
        return getattr(self._result, "lastrowid", None)


# ---------------------------------------------------------------- schema 定义
@dataclass(frozen=True)
class Column:
    name: str
    kind: str = "string"          # string / text / integer / real / bool
    length: int = 255
    nullable: bool = True
    default: Any = None
    primary_key: bool = False
    autoincrement: bool = False


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...] = ()
    indexes: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(f"{self.name}.{name}")


def _c(name: str, kind: str = "string", **kw) -> Column:
    return Column(name=name, kind=kind, **kw)


CORE_TABLES: tuple[Table, ...] = (
    Table(
        name="packages",
        columns=(
            _c("hub_key", primary_key=True, length=255),
            _c("owner", length=255, nullable=False),
            _c("owner_id", length=64),
            _c("platform", length=64),
            _c("order_id", length=255),
            _c("tracking", length=255),
            _c("courier", length=64),
            _c("pickup_code", length=255),
            # 人工补填的取件码：采集器扫到真实码时优先显示真实值，扫不到才用它兜底。
            _c("pickup_code_manual", length=255),
            _c("station", length=255),
            _c("location", length=500),
            _c("goods", length=500),
            _c("status", length=32, nullable=False),
            _c("arrived_at", length=64),
            _c("arrived_at_src", length=32),
            _c("picked_at", length=64),
            _c("first_seen", length=64, nullable=False),
            _c("updated_at", length=64, nullable=False),
            _c("notified_arrived", "bool", default=0),
            _c("notified_picked", "bool", default=0),
            _c("pick_override", length=32),
            _c("override_at", length=64),
            _c("group_id", length=64),
            _c("hidden", "bool", default=0),
        ),
        primary_key=("hub_key",),
        indexes=(
            ("idx_status", ("status",)),
            ("idx_tracking", ("tracking",)),
            ("idx_packages_owner_status", ("owner", "status")),
            ("idx_packages_group_status", ("group_id", "status")),
            ("idx_packages_owner_id", ("owner_id",)),
            ("idx_packages_updated_at", ("updated_at",)),
        ),
    ),
    Table(
        name="devices",
        columns=(
            _c("device", primary_key=True, length=128),
            _c("label", length=255),
            _c("last_seen", length=64),
        ),
        primary_key=("device",),
    ),
    Table(
        name="meta",
        columns=(_c("k", primary_key=True, length=255), _c("v", length=1000)),
        primary_key=("k",),
    ),
)

AUTH_TABLES: tuple[Table, ...] = (
    Table(
        name="groups",
        columns=(
            _c("id", primary_key=True, length=64),
            _c("name", length=255, nullable=False),
            _c("created_at", length=64),
            _c("leader_id", length=64),
            _c("leader_can_invite", "bool", default=0),
        ),
        primary_key=("id",),
    ),
    Table(
        name="users",
        columns=(
            _c("id", primary_key=True, length=64),
            _c("username", length=255, nullable=False),
            _c("pass_hash", length=128, nullable=False),
            _c("salt", length=64, nullable=False),
            _c("role", length=32, nullable=False, default="user"),
            _c("group_id", length=64),
            _c("disabled", "bool", default=0),
            _c("must_change", "bool", default=0),
            _c("avatar_color", length=16),
            _c("avatar_file", length=255),
            _c("created_at", length=64),
            _c("updated_at", length=64),
        ),
        primary_key=("id",),
    ),
    Table(
        name="memberships",
        columns=(
            _c("user_id", length=64, nullable=False),
            _c("group_id", length=64, nullable=False),
            _c("share_enabled", "bool", nullable=False, default=1),
            _c("joined_at", length=64),
        ),
        primary_key=("user_id", "group_id"),
        indexes=(("idx_memberships_group", ("group_id",)),),
    ),
    Table(
        name="invites",
        columns=(
            _c("code", primary_key=True, length=32),
            _c("kind", length=16, nullable=False),
            _c("group_id", length=64, nullable=False),
            _c("creator_id", length=64, nullable=False),
            _c("created_at", "real", nullable=False),
            _c("expires_at", "real", nullable=False),
        ),
        primary_key=("code",),
        indexes=(("idx_invites_expires", ("expires_at",)),),
    ),
    Table(
        # 入群申请：群邀请码由个人申请、群方确认；个人邀请码由群方拉人、本人确认。
        name="join_requests",
        columns=(
            _c("id", "integer", autoincrement=True),
            _c("kind", length=16, nullable=False),        # apply=个人申请入群 / invite=群方拉人
            _c("group_id", length=64, nullable=False),
            _c("applicant_id", length=64, nullable=False), # 想入群的人
            _c("sponsor_id", length=64, nullable=False),   # 发起方（申请本人 / 拉人的群成员）
            _c("status", length=16, nullable=False, default="pending"),  # pending/accepted/rejected
            _c("created_at", length=64, nullable=False),
            _c("resolved_at", length=64),
        ),
        primary_key=("id",),
        indexes=(
            ("idx_joinreq_group_status", ("group_id", "status")),
            ("idx_joinreq_applicant", ("applicant_id", "status")),
        ),
    ),
    Table(
        name="notes",
        columns=(
            _c("id", "integer", autoincrement=True),
            _c("group_id", length=64, nullable=False),
            _c("from_id", length=64, nullable=False),
            _c("to_id", length=64),
            _c("text", length=1000, nullable=False),
            _c("created_at", length=64, nullable=False),
            _c("read_by", length=1000, default=""),
        ),
        primary_key=("id",),
        indexes=(("idx_notes_group_id", ("group_id", "id")),
                 ("idx_notes_to_id", ("to_id", "id"))),
    ),
    Table(
        name="note_reads",
        columns=(
            _c("note_id", "integer", nullable=False),
            _c("user_id", length=64, nullable=False),
            _c("read_at", length=64),
        ),
        primary_key=("note_id", "user_id"),
        indexes=(("idx_note_reads_user", ("user_id", "note_id")),),
    ),
    Table(
        name="note_hides",
        columns=(
            _c("note_id", "integer", nullable=False),
            _c("user_id", length=64, nullable=False),
            _c("hidden_at", length=64),
        ),
        primary_key=("note_id", "user_id"),
        indexes=(("idx_note_hides_user", ("user_id", "note_id")),
                 ("idx_note_hides_note", ("note_id",))),
    ),
    Table(
        name="notify_prefs",
        columns=(
            _c("user_id", primary_key=True, length=64),
            _c("channels", length=1000, nullable=False, default="{}"),
        ),
        primary_key=("user_id",),
    ),
    Table(
        name="sessions",
        columns=(
            _c("token", primary_key=True, length=128),
            _c("user_id", length=64, nullable=False),
            _c("created", "real", nullable=False),
            _c("last_seen", "real", nullable=False),
        ),
        primary_key=("token",),
        indexes=(("idx_sessions_last_seen", ("last_seen",)),),
    ),
    Table(
        name="settings",
        columns=(_c("k", primary_key=True, length=64), _c("v", length=1000, nullable=False)),
        primary_key=("k",),
    ),
)

ALL_TABLES = CORE_TABLES + AUTH_TABLES
TABLE_MAP = {t.name: t for t in ALL_TABLES}
PRIMARY_KEYS = {t.name: t.primary_key for t in ALL_TABLES}


# ---------------------------------------------------------------- URL 归一化
def normalize_url(dsn: str | None = None, driver: str | None = None):
    """把路径、通用 URL 或旧环境变量归一化成 SQLAlchemy URL。"""
    raw = os.getenv("FP_DATABASE_URL") or os.getenv("DATABASE_URL") or dsn
    if not raw:
        raw = os.getenv("HUB_DB") or "./data/hub.sqlite"
    raw = str(raw).strip()

    if "://" not in raw:
        name = (driver or os.getenv("FP_DB_DRIVER") or "sqlite").strip().lower()
        if name != "sqlite":
            raise RuntimeError(
                "非 SQLite 数据库请在 FP_DATABASE_URL（或 DATABASE_URL）中提供完整连接串，"
                "例如 postgresql://user:pass@host:5432/familyparcel。"
            )
        path = str(Path(raw).expanduser())
        raw = "sqlite:///" + path

    url = make_url(raw)
    backend = url.get_backend_name()
    if backend not in SUPPORTED_BACKENDS:
        raise RuntimeError(
            f"暂不支持数据库后端 {backend!r}；当前支持：{', '.join(SUPPORTED_BACKENDS)}。"
        )
    if "+" not in url.drivername:
        url = url.set(drivername=DEFAULT_DRIVERS.get(backend, backend))
    return url


def describe(dsn: str | None = None) -> dict:
    url = normalize_url(dsn)
    return {
        "backend": url.get_backend_name(),
        "driver": url.drivername,
        "url": url.render_as_string(hide_password=True),
        "supported": list(SUPPORTED_BACKENDS),
    }


# ---------------------------------------------------------------- SQL 翻译
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_UPSERT_IGNORE_RE = re.compile(
    r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\s+([A-Za-z_][\w]*)\s*\(([^)]*)\)\s*"
    r"VALUES\s*\(([^)]*)\)\s*$", re.I | re.S)
_UPSERT_REPLACE_RE = re.compile(
    r"^\s*INSERT\s+OR\s+REPLACE\s+INTO\s+([A-Za-z_][\w]*)\s*\(([^)]*)\)\s*"
    r"VALUES\s*\(([^)]*)\)\s*$", re.I | re.S)
_ON_CONFLICT_RE = re.compile(
    r"^\s*INSERT\s+INTO\s+([A-Za-z_][\w]*)\s*\(([^)]*)\)\s*VALUES\s*\(([^)]*)\)\s*"
    r"ON\s+CONFLICT(?:\s*\(([^)]*)\))?\s*DO\s+(UPDATE\s+SET\s+(.+?)|NOTHING)\s*$",
    re.I | re.S)


def _bind_qmarks(sql: str, params: Any) -> tuple[str, dict[str, Any]]:
    """把 SQL 里的 ``?`` 换成 :p0/:p1，并跳过字符串与注释内部的问号。"""
    if isinstance(params, Mapping):
        return sql, dict(params)
    values = list(params or [])
    out: list[str] = []
    i = 0
    count = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"', "`", "["):
            close = "]" if ch == "[" else ch
            out.append(ch)
            i += 1
            while i < n:
                if sql[i] == close:
                    if i + 1 < n and sql[i + 1] == close:
                        out.append(close * 2)
                        i += 2
                        continue
                    out.append(close)
                    i += 1
                    break
                out.append(sql[i])
                i += 1
            continue
        if sql[i:i + 2] == "--":
            j = sql.find("\n", i)
            if j < 0:
                out.append(sql[i:])
                break
            out.append(sql[i:j + 1])
            i = j + 1
            continue
        if sql[i:i + 2] == "/*":
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(sql[i:j])
            i = j
            continue
        if ch == "?":
            out.append(f":p{count}")
            count += 1
            i += 1
            continue
        out.append(ch)
        i += 1
    if count != len(values):
        raise ValueError(f"SQL 占位符数量 {count} 与参数数量 {len(values)} 不一致")
    return "".join(out), {f"p{i}": v for i, v in enumerate(values)}


def _split_list(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


def _quoted_alias_values(values: Sequence[str], columns: Sequence[str], dialect: str) -> str:
    if dialect == "oracle":
        pairs = ", ".join(f"{v} AS {c}" for v, c in zip(values, columns))
        return f"(SELECT {pairs} FROM DUAL) s"
    pairs = ", ".join(values)
    return f"(VALUES ({pairs})) AS s ({', '.join(columns)})"


def _merge_insert(table: str, columns: Sequence[str], values: Sequence[str],
                  conflict: Sequence[str], dialect: str) -> str:
    if not conflict:
        conflict = tuple(PRIMARY_KEYS.get(table, ()))
    if not conflict:
        raise RuntimeError(f"表 {table} 缺少主键，无法生成跨库 INSERT IGNORE")
    using = _quoted_alias_values(values, columns, dialect)
    on = " AND ".join(f"t.{c} = s.{c}" for c in conflict)
    tail = ";" if dialect == "mssql" else ""
    return (
        f"MERGE INTO {table} t USING {using} ON ({on}) "
        f"WHEN NOT MATCHED THEN INSERT ({', '.join(columns)}) "
        f"VALUES ({', '.join('s.' + c for c in columns)}){tail}"
    )


def _merge_update(table: str, columns: Sequence[str], values: Sequence[str],
                  conflict: Sequence[str], assignments: str, dialect: str) -> str:
    if not conflict:
        conflict = tuple(PRIMARY_KEYS.get(table, ()))
    using = _quoted_alias_values(values, columns, dialect)
    on = " AND ".join(f"t.{c} = s.{c}" for c in conflict)
    # Oracle 的 MERGE UPDATE SET 左侧不能带表别名；各库统一用无别名列名。
    assigns = re.sub(r"\b([A-Za-z_]\w*)\s*=\s*excluded\.([A-Za-z_]\w*)",
                     r"\1 = s.\2", assignments)
    tail = ";" if dialect == "mssql" else ""
    return (
        f"MERGE INTO {table} t USING {using} ON ({on}) "
        f"WHEN MATCHED THEN UPDATE SET {assigns} "
        f"WHEN NOT MATCHED THEN INSERT ({', '.join(columns)}) "
        f"VALUES ({', '.join('s.' + c for c in columns)}){tail}"
    )


def _rewrite_limit(sql: str, params: dict[str, Any], dialect: str) -> str:
    match = re.search(r"\bLIMIT\s+(:p\d+|\d+)\s*$", sql, re.I)
    if not match:
        return sql
    token = match.group(1)
    if token.isdigit():
        name = f"fp_limit_{token}"
        params[name] = int(token)
        token = f":{name}"
    sql = sql[:match.start()].rstrip()
    if dialect == "mssql":
        return re.sub(r"^\s*SELECT\s+", f"SELECT TOP({token}) ", sql, count=1, flags=re.I)
    if dialect == "oracle":
        return f"{sql} FETCH FIRST {token} ROWS ONLY"
    return sql + f" LIMIT {token}"


def _rewrite_boolean_order(sql: str) -> str:
    # PostgreSQL/MySQL 也接受 CASE WHEN，统一改写减少方言分支。
    sql = re.sub(
        r"ORDER\s+BY\s+\(\s*([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)?)\s*=\s*"
        r"('(?:[^']|'')*')\s*\)\s+DESC",
        r"ORDER BY CASE WHEN \1 = \2 THEN 1 ELSE 0 END DESC",
        sql, flags=re.I)
    sql = re.sub(
        r"ORDER\s+BY\s+([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)?)\s+IS\s+NULL\s*,",
        r"ORDER BY CASE WHEN \1 IS NULL THEN 1 ELSE 0 END,",
        sql, flags=re.I)
    return sql


def translate(sql: str, params: Any = None, dialect: str = "sqlite") -> tuple[str, dict[str, Any]]:
    """把业务 SQL 翻译为指定方言的 SQLAlchemy ``text()`` 参数形式。"""
    sql, bound = _bind_qmarks(sql, params)
    sql = _rewrite_boolean_order(sql)

    if dialect == "mssql" or dialect == "oracle":
        sql = _rewrite_limit(sql, bound, dialect)

    # INSERT OR IGNORE
    m = _UPSERT_IGNORE_RE.match(sql)
    if m:
        table, cols_raw, vals_raw = m.group(1), m.group(2), m.group(3)
        if dialect == "sqlite":
            return sql, bound
        if dialect == "mysql":
            return f"INSERT IGNORE INTO {table}({cols_raw}) VALUES({vals_raw})", bound
        if dialect == "postgresql":
            return f"INSERT INTO {table}({cols_raw}) VALUES({vals_raw}) ON CONFLICT DO NOTHING", bound
        return _merge_insert(table, _split_list(cols_raw), _split_list(vals_raw),
                             PRIMARY_KEYS.get(table, ()), dialect), bound

    # INSERT OR REPLACE：转成标准 upsert 后再走 ON CONFLICT 分支。
    m = _UPSERT_REPLACE_RE.match(sql)
    if m:
        table, cols_raw, vals_raw = m.group(1), m.group(2), m.group(3)
        cols = _split_list(cols_raw)
        pk = set(PRIMARY_KEYS.get(table, ()))
        assigns = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in pk)
        conflict_sql = f"({', '.join(sorted(pk))})" if pk else ""
        action = f"UPDATE SET {assigns}" if assigns else "NOTHING"
        sql = (f"INSERT INTO {table}({cols_raw}) VALUES({vals_raw}) "
               f"ON CONFLICT{conflict_sql} DO {action}")

    # ON CONFLICT ... DO UPDATE / DO NOTHING
    m = _ON_CONFLICT_RE.match(sql)
    if m:
        table, cols_raw, vals_raw = m.group(1), m.group(2), m.group(3)
        conflict = _split_list(m.group(4) or "") or list(PRIMARY_KEYS.get(table, ()))
        assignments = (m.group(6) or "").strip()
        if dialect in ("sqlite", "postgresql"):
            return sql, bound
        if dialect == "mysql":
            if assignments.lower().startswith("set "):
                assignments = assignments[4:].strip()
            assignments = re.sub(r"\bexcluded\.(\w+)", r"VALUES(\1)", assignments)
            if assignments.lower() == "nothing" or not assignments:
                return f"INSERT INTO {table}({cols_raw}) VALUES({vals_raw}) ON DUPLICATE KEY UPDATE {cols_raw.split(',')[0].strip()}={cols_raw.split(',')[0].strip()}", bound
            return f"INSERT INTO {table}({cols_raw}) VALUES({vals_raw}) ON DUPLICATE KEY UPDATE {assignments}", bound
        if assignments.lower() in ("nothing", ""):
            return _merge_insert(table, _split_list(cols_raw), _split_list(vals_raw),
                                 conflict, dialect), bound
        return _merge_update(table, _split_list(cols_raw), _split_list(vals_raw),
                             conflict, assignments, dialect), bound

    return sql, bound


# 对外暴露给兼容性测试的入口。
translate_for_test = translate


# ---------------------------------------------------------------- Database
class Database:
    """SQLAlchemy 后端，保持 sqlite3.Connection 风格的最小接口。"""

    def __init__(self, dsn: str | None = None, driver: str | None = None):
        self.url = normalize_url(dsn, driver)
        self.backend = self.url.get_backend_name()
        kwargs: dict[str, Any] = {"pool_pre_ping": True, "future": True}
        if self.backend == "sqlite":
            from sqlalchemy.pool import StaticPool
            kwargs.update({
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False, "timeout": 30},
            })
        else:
            kwargs["pool_recycle"] = 1800
        try:
            self.engine: Engine = create_engine(self.url, **kwargs)
            self._conn: Connection = self.engine.connect()
        except (SQLAlchemyError, ImportError) as exc:
            hint = DRIVER_HINTS.get(self.backend)
            raise RuntimeError(
                f"连接 {self.backend} 数据库失败：{exc}"
                + (f"。请安装驱动 {hint}" if hint else "")
            ) from exc
        self.dialect = self.engine.dialect.name
        self.lock = threading.RLock()
        self.lastrowid: Any = None

    # ---- 基础
    @property
    def row_factory(self):
        return CompatRow

    @row_factory.setter
    def row_factory(self, value) -> None:
        # 兼容旧代码里对 row_factory 的赋值；行格式由本类固定。
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        try:
            self._conn.close()
        finally:
            self.engine.dispose()

    def ping(self) -> bool:
        try:
            probe = "SELECT 1 FROM DUAL" if self.dialect == "oracle" else "SELECT 1"
            with self.lock:
                self._conn.execute(text(probe))
            return True
        except SQLAlchemyError:
            return False

    def commit(self) -> None:
        with self.lock:
            self._conn.commit()

    def rollback(self) -> None:
        with self.lock:
            self._conn.rollback()

    def execute(self, sql: str, params: Any = None) -> CompatResult:
        with self.lock:
            pragma = re.fullmatch(
                r"\s*PRAGMA\s+table_info\s*\(\s*([A-Za-z_][\w]*)\s*\)\s*", sql, re.I)
            if pragma:
                return CompatResult(rows=self._pragma_rows(pragma.group(1)),
                                    keys=("cid", "name", "type", "notnull", "dflt_value", "pk"))
            compiled, bound = translate(sql, params, self.dialect)
            for attempt in (0, 1):
                try:
                    result = self._conn.execute(text(compiled), bound)
                    self.lastrowid = getattr(result, "lastrowid", None)
                    return CompatResult(result)
                except (OperationalError, InterfaceError):
                    try:
                        self._conn.rollback()
                        self._conn.close()
                    except SQLAlchemyError:
                        pass
                    if attempt:
                        raise
                    self._conn = self.engine.connect()

    def executescript(self, script: str) -> None:
        for stmt in re.split(r";\s*(?:\r?\n|$)", script.strip()):
            if stmt.strip():
                self.execute(stmt)

    def _pragma_rows(self, table: str) -> list[tuple]:
        rows = []
        for i, col in enumerate(inspect(self.engine).get_columns(table)):
            rows.append((i, col["name"], str(col["type"]),
                         0 if col.get("nullable", True) else 1,
                         col.get("default"), 1 if col.get("primary_key") else 0))
        return rows

    # ---- schema 工具
    def has_table(self, table: str) -> bool:
        return bool(inspect(self.engine).has_table(table))

    def has_column(self, table: str, column: str) -> bool:
        return any(c["name"] == column for c in inspect(self.engine).get_columns(table))

    def has_index(self, table: str, index: str) -> bool:
        return any(i["name"] == index for i in inspect(self.engine).get_indexes(table))

    def _quote(self, name: str) -> str:
        return self.engine.dialect.identifier_preparer.quote(name)

    def _sql_type(self, col: Column) -> str:
        if col.kind == "integer":
            return {
                "sqlite": "INTEGER", "postgresql": "BIGINT", "mysql": "BIGINT",
                "mssql": "BIGINT", "oracle": "NUMBER(19)",
            }[self.dialect]
        if col.kind == "real":
            return {
                "sqlite": "REAL", "postgresql": "DOUBLE PRECISION", "mysql": "DOUBLE",
                "mssql": "FLOAT", "oracle": "NUMBER",
            }[self.dialect]
        if col.kind == "bool":
            return {
                "sqlite": "INTEGER", "postgresql": "INTEGER", "mysql": "TINYINT(1)",
                "mssql": "BIT", "oracle": "NUMBER(1)",
            }[self.dialect]
        if col.kind == "text":
            return {
                "sqlite": "TEXT", "postgresql": "TEXT", "mysql": f"VARCHAR({col.length})",
                "mssql": f"NVARCHAR({col.length})", "oracle": f"VARCHAR2({min(col.length, 4000)})",
            }[self.dialect]
        return {
            "sqlite": f"VARCHAR({col.length})", "postgresql": f"VARCHAR({col.length})",
            "mysql": f"VARCHAR({col.length})", "mssql": f"NVARCHAR({col.length})",
            "oracle": f"VARCHAR2({min(col.length, 4000)})",
        }[self.dialect]

    def _literal(self, value: Any) -> str:
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return "1" if value else "0"
        if isinstance(value, (int, float)):
            return str(value)
        return "'" + str(value).replace("'", "''") + "'"

    def create_table_sql(self, table: Table) -> str:
        parts: list[str] = []
        auto_col = table.primary_key[0] if (
            len(table.primary_key) == 1 and
            any(c.name == table.primary_key[0] and c.autoincrement for c in table.columns)
        ) else None
        for col in table.columns:
            qname = self._quote(col.name)
            sql = f"{qname} {self._sql_type(col)}"
            if col.autoincrement:
                if self.dialect == "sqlite":
                    sql += " PRIMARY KEY AUTOINCREMENT"
                elif self.dialect == "mysql":
                    sql += " AUTO_INCREMENT PRIMARY KEY"
                elif self.dialect == "mssql":
                    sql += " IDENTITY(1,1) PRIMARY KEY"
                else:
                    sql += " GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"
            else:
                if not col.nullable:
                    sql += " NOT NULL"
                if col.default is not None:
                    sql += f" DEFAULT {self._literal(col.default)}"
                if col.primary_key and auto_col is None:
                    sql += " PRIMARY KEY"
            parts.append(sql)
        if auto_col is None and len(table.primary_key) > 1:
            parts.append("PRIMARY KEY (" + ", ".join(self._quote(c) for c in table.primary_key) + ")")
        return f"CREATE TABLE {self._quote(table.name)} (\n  " + ",\n  ".join(parts) + "\n)"

    def create_index_sql(self, table: str, name: str, columns: Sequence[str]) -> str:
        return (f"CREATE INDEX {self._quote(name)} ON {self._quote(table)} "
                f"({', '.join(self._quote(c) for c in columns)})")

    def add_column(self, table: str, name: str, kind: str = "string",
                   *, length: int = 255, default: Any = None, nullable: bool = True) -> None:
        col = Column(name=name, kind=kind, length=length, default=default, nullable=nullable)
        sql = f"ALTER TABLE {self._quote(table)} ADD COLUMN {self._quote(name)} {self._sql_type(col)}"
        if not nullable:
            sql += " NOT NULL"
        if default is not None:
            sql += f" DEFAULT {self._literal(default)}"
        self.execute(sql)
        self.commit()


def ensure_schema(db: Database, tables: Iterable[Table] = ALL_TABLES) -> None:
    """按方言建表建索引；只新增，不改动已有数据。"""
    for table in tables:
        if not db.has_table(table.name):
            db.execute(db.create_table_sql(table))
            db.commit()
        for name, columns in table.indexes:
            if not db.has_index(table.name, name):
                db.execute(db.create_index_sql(table.name, name, columns))
                db.commit()
    db.commit()


def open_db(dsn: str | None = None, driver: str | None = None) -> Database:
    """兼容旧调用：传入 SQLite 路径或非 SQLite 连接串。"""
    return Database(dsn, driver)
