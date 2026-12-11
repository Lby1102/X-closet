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

刘侧定向验收：设置 ``XCLOSET_TEST_POSTGRES_URL`` 后运行
``python scripts/verify_postgres.py --data-handoff``。只在新建测试库内写入；
未设置测试 URL 时跳过，不读取应用数据库的连接串。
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


def _run(cmd: list[str], *, env: dict[str, str], quiet: bool = False) -> int:
    print(f"\n$ {' '.join(cmd)}", flush=True)
    output = subprocess.DEVNULL if quiet else None
    return subprocess.call(cmd, cwd=str(BACKEND), env=env, stdout=output, stderr=output)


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
        help="数据库连接串；定向验收也可通过 XCLOSET_TEST_POSTGRES_URL 传入，避免出现在命令行",
    )
    parser.add_argument(
        "--data-handoff", action="store_true", help="仅运行刘侧真 PostgreSQL 验收（独立临时数据库）"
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

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(BACKEND)
    if args.data_handoff:
        url = (args.url or env.get("XCLOSET_TEST_POSTGRES_URL", "")).strip()
        if not url:
            print("跳过刘侧 PostgreSQL 验收：未设置 XCLOSET_TEST_POSTGRES_URL")
            return 0
        env["XCLOSET_TEST_POSTGRES_URL"] = url
        return _run(
            [sys.executable, "-m", "pytest", "-q", "--tb=short", "tests/test_postgres_data_handoff.py"],
            env=env,
        )

    url = _normalize((args.url or env.get("XCLOSET_DATABASE_URL") or DEFAULT_URL).strip())
    is_sqlite = url.startswith("sqlite")
    print("数据库类型：SQLite" if is_sqlite else "数据库类型：PostgreSQL")
    if is_sqlite and not args.allow_sqlite:
        print(
            "拒绝：这是 SQLite。PostgreSQL 联合验证请传 --url "
            "postgresql+psycopg2://user:pass@host:5432/db，"
            "或先 docker compose up -d db。"
        )
        return 2

    env["XCLOSET_DATABASE_URL"] = url
    env["XCLOSET_ACCEPTANCE_DATABASE_URL"] = url

    # ① 连通性
    try:
        from sqlalchemy import create_engine, text

        engine = create_engine(url, pool_pre_ping=True)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        engine.dispose()
        print("连通性：OK")
    except Exception as exc:
        print(f"连不上：{type(exc).__name__}（不显示连接详情）")
        print("提示：docker compose up -d db  然后等 healthcheck 通过")
        return 2

    # ② 迁移
    if not args.skip_migrate:
        code = _run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, quiet=True)
        if code != 0:
            print("迁移失败")
            return code

    # ③ 结构一致性
    code = _run([sys.executable, "-m", "alembic", "check"], env=env, quiet=True)
    if code != 0:
        print("alembic check 失败：模型与库结构有差异")
        return code

    # ④ 统一验收（同一个 URL）
    code = _run(
        [
            sys.executable,
            "scripts/acceptance_unified.py",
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
        print(f"  （统计失败：{type(exc).__name__}）")

    print("\nPostgreSQL 联合验证：通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
