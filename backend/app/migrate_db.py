"""把 FamilyParcel 数据从任意支持的数据库复制到另一个数据库。

用途：当前飞牛部署使用 SQLite，将来切换到 PostgreSQL / MySQL / SQL Server /
Oracle 时，先由新库自动建表，再把老库数据复制过去。

示例：

    # SQLite → PostgreSQL
    python -m app.migrate_db \
      --from /vol1/1000/FamilyParcel/data/hub.sqlite \
      --to 'postgresql://fp:secret@<数据库主机>:5432/familyparcel'

    # SQLite → MySQL
    python -m app.migrate_db \
      --from ./data/hub.sqlite \
      --to 'mysql://fp:secret@<数据库主机>:3306/familyparcel'

    # 只预览，不写入
    python -m app.migrate_db --from ./data/hub.sqlite \
      --to 'mssql://fp:secret@<数据库主机>:1433/familyparcel' --dry-run

注意：默认会清空目标库中的 FamilyParcel 表后再写入，请先备份目标库。
"""

from __future__ import annotations

import argparse
import os
from typing import Iterable

from . import db as db_mod


def copy_table(src: db_mod.Database, dst: db_mod.Database, table: db_mod.Table) -> int:
    if not src.has_table(table.name):
        return 0
    auto_cols = {c.name for c in table.columns if c.autoincrement}
    cols = [c.name for c in table.columns
            if c.name not in auto_cols and src.has_column(table.name, c.name)]
    if not cols:
        return 0
    rows = src.execute(f"SELECT {', '.join(cols)} FROM {table.name}").fetchall()
    if not rows:
        return 0
    placeholders = ", ".join("?" for _ in cols)
    insert_sql = (f"INSERT INTO {table.name}({', '.join(cols)}) "
                  f"VALUES({placeholders})")
    for row in rows:
        dst.execute(insert_sql, [row[c] for c in cols])
    dst.commit()
    return len(rows)


def migrate(source: str | None, target: str | None, *, dry_run: bool = False,
            tables: Iterable[db_mod.Table] = db_mod.ALL_TABLES) -> dict[str, int]:
    source = source or os.getenv("HUB_DB") or "./data/hub.sqlite"
    target = target or os.getenv("FP_DATABASE_URL") or os.getenv("DATABASE_URL") or ""
    if not target:
        raise RuntimeError("请用 --to 或 FP_DATABASE_URL 指定目标数据库")
    src = db_mod.open_db(source)
    dst = db_mod.open_db(target)
    result: dict[str, int] = {}
    try:
        if not dry_run:
            db_mod.ensure_schema(dst, tables)
        for table in tables:
            count = copy_table(src, dst, table) if not dry_run else (
                len(src.execute(f"SELECT 1 FROM {table.name}").fetchall())
                if src.has_table(table.name) else 0
            )
            result[table.name] = count
        if not dry_run:
            dst.commit()
        return result
    finally:
        src.close()
        dst.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="复制 FamilyParcel 数据库")
    parser.add_argument("--from", dest="source", default=None,
                        help="源 SQLite 路径或数据库 URL（默认 HUB_DB）")
    parser.add_argument("--to", dest="target", default=None,
                        help="目标数据库 URL（默认 FP_DATABASE_URL / DATABASE_URL）")
    parser.add_argument("--dry-run", action="store_true", help="只统计行数，不写入目标库")
    args = parser.parse_args()
    counts = migrate(args.source, args.target, dry_run=args.dry_run)
    for name, count in counts.items():
        print(f"{name}: {count}")
    print("预览完成，未写入目标库" if args.dry_run else "迁移完成")


if __name__ == "__main__":
    main()
