"""PostgreSQL 联合验证：迁移 → 统一验收 → 关键表计数。

给徐宇飞 / 刘博远的「PostgreSQL 验证方式」：

```powershell
# ① 起数据库（仓库根目录）
docker compose up -d db

# ② 一条命令跑完迁移 + 验收
cd backend
.venv\\Scripts\\python.exe scripts/verify_postgres.py `
    --url "postgresql+psycopg2://xcloset:xcloset@127.0.0.1:5432/xcloset"

# ③ 已有库、只想复跑验收
.venv\\Scripts\\python.exe scripts/verify_postgres.py --skip-migrate
```

它会依次做四件事并返回非零退出码表示失败：

1. 连通性检查（拒绝 SQLite，除非显式 ``--allow-sqlite`` 做本地冒烟）；
2. ``alembic upgrade head``；
3. ``alembic check``（模型与库结构无差异）；
4. 用同一个 URL 跑 ``scripts/acceptance_unified.py``（14 项），最后打印各表行数。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

DEFAULT_URL = "postgresql+psycopg2://xcloset:xcloset@127.0.0.1:5432/xcloset"

TABLES = (
    "users",
    "images",
    "garments",
    "inspirations",
    "outfits",
    "recommendations",
    "feedbacks",
    "profiles",
    "jobs",
    "idempotency_keys",
    "plans",
)


def _normalize(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://") :]
    if url.startswith("postgres://"):
        return "postgresql+psycopg2://" + url[len("postgres://") :]
    return url


def _run(cmd: list[str], *, env: dict[str, str]) -> int:
    print(f"\n$ {' '.join(cmd)}", flush=True)
    return subprocess.call(cmd, cwd=str(BACKEND), env=env)


def _table_counts(url: str) -> dict[str, int]:
    from sqlalchemy import create_engine, text

    engine = create_engine(url, pool_pre_ping=True)
    counts: dict[str, int] = {}
    with engine.connect() as connection:
        for table in TABLES:
            counts[table] = int(
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar() or 0
            )
    engine.dispose()
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PostgreSQL 联合验证")
    parser.add_argument(
        "--url",
        default=os.environ.get("XCLOSET_DATABASE_URL") or DEFAULT_URL,
        help=f"数据库连接串，默认 {DEFAULT_URL}",
    )
    parser.add_argument("--skip-migrate", action="store_true", help="跳过 alembic upgrade")
    parser.add_argument(
        "--allow-sqlite",
        action="store_true",
        help="允许 SQLite（仅本地冒烟，不算 PostgreSQL 验证）",
    )
    parser.add_argument("--user", default="u_1")
    parser.add_argument("--other", default="u_2")
    args = parser.parse_args(argv)

    url = _normalize(args.url.strip())
    is_sqlite = url.startswith("sqlite")
    print(f"目标数据库：{url}")
    if is_sqlite and not args.allow_sqlite:
        print(
            "拒绝：这是 SQLite。PostgreSQL 联合验证请传 --url "
            "postgresql+psycopg2://user:pass@host:5432/db，"
            "或先 docker compose up -d db。"
        )
        return 2

    env = dict(os.environ)
    env["XCLOSET_DATABASE_URL"] = url
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(BACKEND)

    # ① 连通性
    try:
        from sqlalchemy import create_engine, text

        engine = create_engine(url, pool_pre_ping=True)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        engine.dispose()
        print("连通性：OK")
    except Exception as exc:
        print(f"连不上：{exc}")
        print("提示：docker compose up -d db  然后等 healthcheck 通过")
        return 2

    # ② 迁移
    if not args.skip_migrate:
        code = _run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env)
        if code != 0:
            print("迁移失败")
            return code

    # ③ 结构一致性
    code = _run([sys.executable, "-m", "alembic", "check"], env=env)
    if code != 0:
        print("alembic check 失败：模型与库结构有差异")
        return code

    # ④ 统一验收（同一个 URL）
    code = _run(
        [
            sys.executable,
            "scripts/acceptance_unified.py",
            "--database-url",
            url,
            "--user",
            args.user,
            "--other",
            args.other,
        ],
        env=env,
    )
    if code != 0:
        print("统一验收失败")
        return code

    print("\n各表行数：")
    try:
        for table, count in _table_counts(url).items():
            print(f"  {table:20s} {count}")
    except Exception as exc:  # pragma: no cover - 统计失败不影响结论
        print(f"  （统计失败：{exc}）")

    print("\nPostgreSQL 联合验证：通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
