"""PR #5（cb1d5ee）统一后端接入口径复测脚本（评审用，不改仓库代码）。

覆盖用户这轮要求的重点验证与四个疑点，逐条打印 PASS/FAIL 与证据；
不依赖网络（趋势抓取注入假 fetcher）。退出码 1 表示存在 FAIL。

    cd backend
    python scripts/repro_pr5_verify.py

注意：本脚本只在「本地沙箱环境」需要两个环境变量（临时目录/临时目录权限），
与仓库代码无关：
    XCLOSET_TEMP=<可写临时目录>   # 本机 TEMP 不可写时
    PYTHONPATH=<sitecustomize 目录># tempfile.mkdtemp 生成的 0700 目录在本机不可写
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import traceback
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.core.db import Database  # noqa: E402
from app.db.models import FeedbackRow, JobRow, ProfileRow, ProfileRow as _ProfileRow  # noqa: E402
from app.db.models import InspirationRow  # noqa: E402
from app.integration.sql_storage import SqlProfileStore  # noqa: E402
from app.main import create_app  # noqa: E402
from app.shared.models import RecommendationDraft  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 128 + b"\xff\xd9"
USER, OTHER = "u_1", "u_2"

PASSED = 0
FAILED = 0
EVIDENCE: list[str] = []


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  [OK]   {label}")
    else:
        FAILED += 1
        line = f"  [FAIL] {label}  {detail}"
        print(line)
        EVIDENCE.append(line)


def note(label: str, detail: object = "") -> None:
    print(f"  [NOTE] {label}  {detail}")


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# 固定流水线
# --------------------------------------------------------------------------- #
def upload(client, user=USER):
    resp = client.post(
        "/api/v1/images",
        headers={"X-User-Id": user},
        files={"file": ("a.jpg", JPEG, "image/jpeg")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]["image_id"]


def wait_job(client, job_id, user=USER, timeout=20.0):
    import time

    deadline = time.time() + timeout
    job = client.get(f"/api/v1/jobs/{job_id}", headers={"X-User-Id": user}).json()["data"]
    while job["status"] in ("queued", "running") and time.time() < deadline:
        time.sleep(0.03)
        job = client.get(
            f"/api/v1/jobs/{job_id}", headers={"X-User-Id": user}
        ).json()["data"]
    return job


def add_garment(client, image_id, *, category="top", color="white", style_tags=None, user=USER):
    resp = client.post(
        "/api/v1/garments",
        headers={"X-User-Id": user},
        json={
            "image_id": image_id,
            "tags": {
                "category": category,
                "color": color,
                "warmth": "light",
                "style_tags": style_tags or [],
            },
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]["garment_id"]


def recommend(client, key, user=USER, reference_image_id=None):
    payload = {"city": "上海", "date": "2026-12-10", "scene": "commute"}
    if reference_image_id:
        payload["reference_image_id"] = reference_image_id
    resp = client.post(
        "/api/v1/recommendations",
        headers={"X-User-Id": user, "Idempotency-Key": key},
        json=payload,
    )
    assert resp.status_code == 202, resp.text
    return wait_job(client, resp.json()["data"]["job_id"], user=user)


def garment_ids(client, user=USER, category=None):
    url = "/api/v1/garments"
    if category:
        url += f"?category={category}"
    items = client.get(url, headers={"X-User-Id": user}).json()["data"]["items"]
    return [item["garment_id"] for item in items]


def new_settings(tmp: Path, name: str) -> Settings:
    return Settings(
        job_backend="inline",
        weather_fixtures="hot",
        database_url=f"sqlite:///{(tmp / name).as_posix()}",
        media_root=str(tmp / "uploads"),
        preset_users=f"{USER},{OTHER}",
    )


# --------------------------------------------------------------------------- #
# A. 同进程：入库前不可见 / 三方同 id / 用户隔离
# --------------------------------------------------------------------------- #
def section_same_process(tmp: Path) -> tuple[Settings, list[str]]:
    print("\n[A] 同进程：入库前不可见 / HTTP·推荐·复核同一 garment_id / 用户隔离")
    settings = new_settings(tmp, "a.db")
    app = create_app(settings, start_worker=False)
    with TestClient(app) as client:
        services = app.state.services
        image_id = upload(client)
        job = client.post(
            "/api/v1/garments:analyze",
            headers={"X-User-Id": USER, "Idempotency-Key": f"an-{image_id}"},
            json={"image_id": image_id},
        ).json()["data"]
        analyzed = wait_job(client, job["job_id"])
        check("识别任务成功（拿到 tags）", analyzed["status"] == "succeeded", analyzed.get("error"))

        # A1 确认入库之前，任何一方都看不到
        check("入库前 GET /garments 为空", garment_ids(client) == [], garment_ids(client))
        check("入库前 wardrobe.list 为空", run(services.wardrobe.list(USER)) == [])
        ghost = RecommendationDraft(outfits=[{"garment_ids": ["gar_not_confirmed"], "reason": "x"}])
        ghost_review = run(services.review.check(USER, ghost, None, None))
        check("入库前复核不通过（不存在的 id）", not ghost_review.passed, ghost_review.model_dump())
        ref_image = upload(client)
        closet_before, _ = run(services.closet.search_with_warnings(USER, ref_image, 10))
        check("入库前以图搜衣候选为空", closet_before == [], closet_before)

        # A2 确认入库 → 三方同一 garment_id
        garment_id = add_garment(client, image_id, category="top", style_tags=["minimal"])
        check("HTTP 入库查询就是新 garment_id", garment_ids(client) == [garment_id], garment_ids(client))
        wardrobe_ids = [item.garment_id for item in run(services.wardrobe.list(USER))]
        check("wardrobe.list 看到同一 garment_id", wardrobe_ids == [garment_id], wardrobe_ids)
        draft = RecommendationDraft(outfits=[{"garment_ids": [garment_id], "reason": "验收"}])
        review = run(services.review.check(USER, draft, None, None))
        check("复核通过同一 garment_id", review.passed, review.model_dump())
        check(
            "复核留痕就是同一 garment_id",
            services.review.calls[-1]["garment_ids"] == [garment_id],
            services.review.calls[-1],
        )

        # 推荐链路：只用 SQL 衣橱里的单品，并触发复核
        for category in ("bottom", "shoes"):
            add_garment(client, upload(client), category=category, style_tags=["minimal"])
        rec = recommend(client, "a-rec-1")
        check("推荐任务成功", rec["status"] == "succeeded", rec.get("error"))
        if rec["status"] == "succeeded":
            used = {gid for outfit in rec["result"]["outfits"] for gid in outfit["garment_ids"]}
            check("推荐只使用 SQL 衣橱单品", used <= set(garment_ids(client)), used - set(garment_ids(client)))
            check(
                "推荐触发的复核留痕与衣橱一致",
                set(services.review.calls[-1]["garment_ids"]) == used,
                services.review.calls[-1],
            )

        # A3 用户隔离
        check("其他用户 GET /garments 为空", garment_ids(client, OTHER) == [], garment_ids(client, OTHER))
        check("其他用户 wardrobe.list 为空", run(services.wardrobe.list(OTHER)) == [])
        other_review = run(services.review.check(OTHER, draft, None, None))
        check("其他用户复核不通过", not other_review.passed, other_review.model_dump())
        check("复核留痕 user_id 是另一个用户", services.review.calls[-1]["user_id"] == OTHER)

        expected_ids = [garment_id]
        expected_ids += [gid for gid in garment_ids(client) if gid != garment_id]

    app.state.services.close()
    return settings, expected_ids


# --------------------------------------------------------------------------- #
# B. 服务重建后衣橱仍可读
# --------------------------------------------------------------------------- #
def section_rebuild(tmp: Path, settings: Settings, expected_ids: list[str]) -> None:
    print("\n[B] 服务重建（新实例、同一 SQLite 文件）后衣橱仍可读取")
    # 原实例已关闭；用同一 settings 重新建一个服务实例
    app2 = create_app(settings, start_worker=False)
    with TestClient(app2) as client:
        services = app2.state.services
        got = garment_ids(client)
        check("重建后 GET /garments 仍是同一批 garment_id", got == expected_ids, {"got": got, "expected": expected_ids})
        rebuilt = [item.garment_id for item in run(services.wardrobe.list(USER))]
        check("重建后 wardrobe.list 仍是同一批 garment_id", rebuilt == expected_ids, {"got": rebuilt, "expected": expected_ids})
        draft = RecommendationDraft(outfits=[{"garment_ids": expected_ids[:1], "reason": "重建"}])
        review = run(services.review.check(USER, draft, None, None))
        check("重建后复核仍通过", review.passed, review.model_dump())
        ref = upload(client)
        try:
            candidates, warnings = run(services.closet.search_with_warnings(USER, ref, 10))
        except Exception as exc:  # noqa: BLE001
            candidates, warnings = None, [f"{type(exc).__name__}: {exc}"]
        note("重建后以图搜衣 candidates", [c.garment_id for c in candidates] if candidates is not None else candidates)
        note("重建后以图搜衣 warnings", warnings)
        check(
            "重建后以图搜衣仍能召回已确认单品",
            bool(candidates) and set(expected_ids) & {c.garment_id for c in candidates} == set(expected_ids),
            [c.garment_id for c in candidates] if candidates is not None else candidates,
        )
    app2.state.services.close()


# --------------------------------------------------------------------------- #
# C. PATCH 完整标签 + 另一个服务实例查询/检索
# --------------------------------------------------------------------------- #
def section_patch_cross_instance(tmp: Path) -> None:
    print("\n[C] PATCH 完整标签后，另一个服务实例查询和检索看到最新品类")
    settings = new_settings(tmp, "c.db")
    app_a = create_app(settings, start_worker=False)
    app_b = create_app(settings, start_worker=False)
    with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        services_a = app_a.state.services
        services_b = app_b.state.services

        # 各品类两件，方便按品类检索
        ids: dict[str, list[str]] = {"top": [], "bottom": [], "shoes": []}
        for category, colors in (("top", ["white", "black"]), ("bottom", ["navy", "beige"]), ("shoes", ["white", "black"])):
            for color in colors:
                ids[category].append(
                    add_garment(client_a, upload(client_a), category=category, color=color, style_tags=["minimal"])
                )
        patch_target = ids["top"][0]
        ref = upload(client_a)

        # PATCH 完整标签：top -> bottom
        patched = client_a.patch(
            f"/api/v1/garments/{patch_target}",
            headers={"X-User-Id": USER},
            json={"tags": {"category": "bottom", "color": "white", "warmth": "light", "style_tags": ["minimal"]}},
        )
        check("PATCH 返回 200 且品类为 bottom", patched.status_code == 200 and patched.json()["data"]["tags"]["category"] == "bottom", patched.text[:300])

        # 另一个实例（B）的 SQL 查询
        top_ids_b = garment_ids(client_b, category="top")
        bottom_ids_b = garment_ids(client_b, category="bottom")
        check("实例 B 的 top 查询已不含被改单品", patch_target not in top_ids_b, top_ids_b)
        check("实例 B 的 bottom 查询含被改单品", patch_target in bottom_ids_b, bottom_ids_b)
        check(
            "实例 B 的 GET /garments 显示最新品类",
            any(
                item["garment_id"] == patch_target and item["tags"]["category"] == "bottom"
                for item in client_b.get("/api/v1/garments", headers={"X-User-Id": USER}).json()["data"]["items"]
            ),
        )

        # 实例 B 的以图搜衣（新实例向量库为空 → ensure_indexed 懒补建）
        candidates_b, warnings_b = run(services_b.closet.search_with_warnings(USER, ref, 10))
        got_b = [c.garment_id for c in candidates_b]
        note("实例 B 以图搜衣 candidates", got_b)
        note("实例 B 以图搜衣 warnings", warnings_b)
        check(
            "实例 B 检索能看到最新品类（bottom 里有被改单品）",
            patch_target in got_b,
            {"got": got_b, "expected_contains": patch_target, "bottom": ids["bottom"]},
        )

        # 实例 A（PATCH 发起方）自身的检索
        candidates_a, warnings_a = run(services_a.closet.search_with_warnings(USER, ref, 10))
        got_a = [c.garment_id for c in candidates_a]
        note("实例 A 以图搜衣 candidates", got_a)
        note("实例 A 以图搜衣 warnings", warnings_a)
        check(
            "发起 PATCH 的实例 A 检索也能看到最新品类",
            patch_target in got_a,
            {"got": got_a, "expected_contains": patch_target},
        )

        # 向量库里的 category 键（直接看进程内实现）
        data_b = getattr(services_b.wardrobe.vectors, "_data", {}).get(USER, {})
        keys = {gid: record.category for gid, record in data_b.items()}
        note("实例 B 向量库 category 键（采样）", dict(list(keys.items())[:4]))
        bad = {gid: cat for gid, cat in keys.items() if cat not in ("top", "bottom", "shoes", "dress", "outerwear")}
        check("向量库 category 键是纯字符串品类值", not bad, bad)

        # SQL 里的 tags 快照
        with services_a.db.session() as session:
            from app.db.models import GarmentRow

            row = session.get(GarmentRow, patch_target)
            note("SQL garments.tags 快照", row.tags if row is not None else None)
            check("SQL tags.category 存的是字符串值", (row.tags or {}).get("category") == "bottom", (row.tags or {}))

    app_a.state.services.close()
    app_b.state.services.close()


# --------------------------------------------------------------------------- #
# D. 疑点 1：反馈未填 style_tags，权重不变
# --------------------------------------------------------------------------- #
def section_feedback_weights(tmp: Path) -> None:
    print("\n[D] 疑点 1：反馈未填写 style_tags，记忆任务成功但权重不变")
    settings = new_settings(tmp, "d.db")
    app = create_app(settings, start_worker=False)
    with TestClient(app) as client:
        services = app.state.services
        gid = add_garment(client, upload(client), category="top", style_tags=["minimal"])
        add_garment(client, upload(client), category="bottom", style_tags=["business"])
        add_garment(client, upload(client), category="shoes", style_tags=["minimal"])
        rec = recommend(client, "d-rec")
        check("推荐成功（拿到 outfit）", rec["status"] == "succeeded", rec.get("error"))
        outfit_id = rec["result"]["outfits"][0]["outfit_id"]
        outfit = client.get(f"/api/v1/recommendations/{rec['result']['recommendation_id']}", headers={"X-User-Id": USER}).json()["data"]["outfits"][0]
        outfit_tags = {
            tag
            for garment_id in outfit["garment_ids"]
            for item in client.get("/api/v1/garments", headers={"X-User-Id": USER}).json()["data"]["items"]
            if item["garment_id"] == garment_id
            for tag in item["tags"]["style_tags"]
        }
        note("该 outfit 单品的 style_tags（期望计权依据）", sorted(outfit_tags))

        resp = client.post(
            "/api/v1/feedback",
            headers={"X-User-Id": USER, "Idempotency-Key": "d-fb-1"},
            json={"outfit_id": outfit_id, "action": "like", "reason": "合身"},
        )
        check("反馈创建 201", resp.status_code == 201, resp.text[:300])
        body = resp.json()["data"]
        mem = wait_job(client, body["memory_job_id"])
        check("记忆任务成功", mem["status"] == "succeeded", mem.get("error"))
        with services.db.session() as session:
            fb = session.get(FeedbackRow, body["feedback_id"])
            profile = session.get(ProfileRow, USER)
            fb_tags = list(fb.style_tags or []) if fb is not None else None
            version = int(profile.version) if profile is not None else None
            weights = dict(profile.learned_weights or {}) if profile is not None else None
        note("feedback 行 style_tags", fb_tags)
        note("profiles.version / learned_weights", {"version": version, "learned_weights": weights})
        check("反馈行落了 style_tags（供记忆计权）", bool(fb_tags), fb_tags)
        check("记忆任务把权重改成非空", bool(weights), weights)
        check(
            "学习到的权重与 outfit style_tags 对应",
            set(weights or {}) & outfit_tags,
            {"weights": weights, "outfit_tags": sorted(outfit_tags)},
        )
    app.state.services.close()


# --------------------------------------------------------------------------- #
# E. 疑点 2：反馈落库与 memory Job 两个事务
# --------------------------------------------------------------------------- #
def section_feedback_transaction(tmp: Path) -> None:
    print("\n[E] 疑点 2：反馈落库与 memory Job 是否同一事务")
    settings = new_settings(tmp, "e.db")
    app = create_app(settings, start_worker=False)
    with TestClient(app) as client:
        services = app.state.services
        add_garment(client, upload(client), category="top", style_tags=["minimal"])
        add_garment(client, upload(client), category="bottom", style_tags=["minimal"])
        add_garment(client, upload(client), category="shoes", style_tags=["minimal"])
        rec = recommend(client, "e-rec")
        outfit_id = rec["result"]["outfits"][0]["outfit_id"]

        original_submit = services.jobs.submit
        calls = {"n": 0}

        async def failing_submit(*args, **kwargs):
            calls["n"] += 1
            raise RuntimeError("模拟：Job 创建失败（DB 抖动/未注册 handler 等）")

        services.jobs.submit = failing_submit  # type: ignore[assignment]
        note("注入点：JobService.submit 已替换为抛错实现", "services.jobs.submit")
        try:
            resp = client.post(
                "/api/v1/feedback",
                headers={"X-User-Id": USER, "Idempotency-Key": "e-fb-1"},
                json={"outfit_id": outfit_id, "action": "like"},
            )
        except Exception as exc:  # noqa: BLE001 - TestClient 默认 re-raise 服务端异常
            resp = None
            note("Job 创建失败导致服务端异常", f"{type(exc).__name__}: {exc}")
        finally:
            services.jobs.submit = original_submit  # type: ignore[assignment]
        note(
            "Job 创建被注入失败时 /feedback 的响应",
            {"status": getattr(resp, "status_code", None), "body": getattr(resp, "text", "")[:160]},
        )
        check(
            "Job 创建失败时 /feedback 不返回成功",
            resp is None or resp.status_code >= 400,
            getattr(resp, "status_code", None),
        )
        with services.db.session() as session:
            import sqlalchemy as sa

            fb_rows = session.scalars(sa.select(FeedbackRow)).all()
            job_rows = session.scalars(sa.select(JobRow).where(JobRow.type == "memory_update")).all()
        note("失败后 feedbacks 行数 / memory_update Job 行数", {"feedbacks": len(fb_rows), "memory_jobs": len(job_rows)})
        check(
            "反馈与记忆 Job 原子：Job 未建成时不应留下反馈行",
            len(fb_rows) == 0,
            {"feedbacks": [(r.feedback_id, r.outfit_id) for r in fb_rows], "memory_jobs": len(job_rows)},
        )
    app.state.services.close()


# --------------------------------------------------------------------------- #
# F. 疑点 3：SqlProfileStore.commit 跨实例版本检查
# --------------------------------------------------------------------------- #
def section_profile_commit(tmp: Path) -> None:
    print("\n[F] 疑点 3：SqlProfileStore.commit 版本检查能否阻止跨实例并发覆盖")
    from app.liuboyuan.memory import MemoryState

    db_path = tmp / "f.db"
    url = f"sqlite:///{db_path.as_posix()}"
    db_a, db_b = Database(url), Database(url)
    db_a.create_all()
    store_a, store_b = SqlProfileStore(db_a), SqlProfileStore(db_b)
    user = "u_commit"

    # F1 顺序执行：第二个 commit 能检测到版本变化（现状可通过）
    first = run(store_a.commit(user, MemoryState(version=1, learned_weights={"minimal": 1.0}), 0))
    try:
        run(store_b.commit(user, MemoryState(version=1, learned_weights={"business": 2.0}), 0))
        sequential_conflict = False
    except Exception as exc:  # noqa: BLE001
        sequential_conflict = type(exc).__name__ == "StoreConflict"
    check("顺序提交时版本检查生效（StoreConflict）", sequential_conflict)
    note("顺序提交后 store_a 的第一次提交结果", first.model_dump())

    # 重置成一条 version=0 的画像行，聚焦「两实例并发改同一行」
    with db_a.session() as session:
        row = session.get(ProfileRow, user)
        if row is not None:
            session.delete(row)
    with db_a.session() as session:
        session.add(
            ProfileRow(
                user_id=user,
                version=0,
                explicit={},
                learned_weights={},
                applied_feedback_ids=[],
            )
        )

    # F2 并发窗口：两个实例都读到 v0 后再各自提交（barrier 强制读-读-写-写）
    barrier = threading.Barrier(2, timeout=15)
    errors: dict[str, str] = {}
    committed: dict[str, object] = {}

    def wrap_session(database: Database):
        original = database.session

        class BarrierSession:
            def __init__(self, real):
                self._real = real

            def get(self, *args, **kwargs):
                result = self._real.get(*args, **kwargs)
                barrier.wait()
                return result

            def __getattr__(self, name):
                return getattr(self._real, name)

        def session():
            from contextlib import contextmanager

            @contextmanager
            def _ctx():
                with original() as real:
                    yield BarrierSession(real)

            return _ctx()

        return session

    original_session_a = db_a.session
    original_session_b = db_b.session
    store_a.db.session = wrap_session(db_a)  # type: ignore[method-assign]
    store_b.db.session = wrap_session(db_b)  # type: ignore[method-assign]

    state_a = MemoryState(version=1, learned_weights={"minimal": 1.0}, applied_feedback_ids=["fb_a"])
    state_b = MemoryState(version=1, learned_weights={"business": 2.0}, applied_feedback_ids=["fb_b"])

    def worker(tag: str, store: SqlProfileStore, state: MemoryState) -> None:
        try:
            committed[tag] = run(store.commit(user, state, 0)).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001
            errors[tag] = type(exc).__name__

    threads = [
        threading.Thread(target=worker, args=("A", store_a, state_a)),
        threading.Thread(target=worker, args=("B", store_b, state_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    # 还原会话工厂，避免最终读库再次撞 barrier
    db_a.session = original_session_a  # type: ignore[method-assign]
    db_b.session = original_session_b  # type: ignore[method-assign]

    with db_a.session() as session:
        row = session.get(ProfileRow, user)
        final = {
            "version": int(row.version) if row is not None else None,
            "learned_weights": dict(row.learned_weights or {}) if row is not None else None,
            "applied": list(row.applied_feedback_ids or []) if row is not None else None,
        }
    note("并发提交结果", {"committed": committed, "errors": errors, "final_row": final})
    check(
        "并发窗口下只有一个提交成功",
        len(committed) == 1,
        {"committed": committed, "errors": errors},
    )
    check(
        "失败方是 StoreConflict（可重试的 409），不是 IntegrityError/OperationalError",
        len(errors) == 1 and "StoreConflict" in errors.values(),
        {"committed": committed, "errors": errors},
    )
    check(
        "最终行只保留唯一成功提交方的权重（不丢失更新）",
        len(committed) == 1
        and final["learned_weights"] == next(iter(committed.values()))["learned_weights"],
        {"final": final, "committed": committed},
    )
    store_a.db.close() if hasattr(store_a.db, "close") else None
    db_a.dispose()
    db_b.dispose()
# --------------------------------------------------------------------------- #
# G. 疑点 4：趋势采集调用 add_collected，但 SqlInspirationsAdapter 未实现
# --------------------------------------------------------------------------- #
def section_trends_inspirations(tmp: Path) -> None:
    print("\n[G] 疑点 4：趋势采集调用 add_collected，但 SqlInspirationsAdapter 未实现该方法")
    from app.liuboyuan.trends import FetchedPage, parse_page

    settings = new_settings(tmp, "g.db")
    app = create_app(settings, start_worker=False)
    with TestClient(app) as client:
        services = app.state.services
        html = (
            "<html><head><title>Minimal spring trends</title></head><body>"
            "<p>minimal clean spring commuting outfit ideas</p>"
            "<img src='https://example.com/look-1.jpg'/>"
            "</body></html>"
        )

        class FakeFetcher:
            async def fetch(self, url: str) -> FetchedPage:
                return parse_page(url, html)

        services.trends._fetcher = FakeFetcher()
        services.trends._sources = ["https://example.com/trends-feed"]

        note("装配给 trends 的 inspirations 适配器", type(services.trends._inspiration_service()).__name__)
        job_resp = client.post(
            "/api/v1/inspirations:collect",
            headers={"X-User-Id": USER, "Idempotency-Key": "g-collect"},
            json={"style": "minimal", "season": "spring"},
        )
        check("采集任务提交 202", job_resp.status_code == 202, job_resp.text[:200])
        job = wait_job(client, job_resp.json()["data"]["job_id"])
        note("采集 Job 状态/结果/warnings", {"status": job["status"], "result": job.get("result"), "warnings": job.get("warnings")})
        check("采集任务成功", job["status"] == "succeeded", job.get("error"))
        check("采集到了趋势案例（added_count>0）", (job.get("result") or {}).get("added_count", 0) > 0, job.get("result"))
        warnings_text = " ".join(job.get("warnings") or [])
        check("采集没有写出 INSPIRATION_WRITE_FAILED", "INSPIRATION_WRITE_FAILED" not in warnings_text, job.get("warnings"))
        with services.db.session() as session:
            import sqlalchemy as sa

            rows = session.scalars(sa.select(InspirationRow)).all()
            names = [row.inspiration_id for row in rows]
        note("采集后 SQL inspirations 行", names)
        check("采集结果写进 SQL inspirations 表", bool(names), names)
        listed = client.get("/api/v1/inspirations", headers={"X-User-Id": USER}).json()["data"]["items"]
        check("GET /inspirations 能读到采集结果", bool(listed), listed)
        note("趋势仓储类型（进程内？）", type(services.trends._repository).__name__)
    app.state.services.close()


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> int:
    global PASSED, FAILED
    tmp = Path(tempfile.mkdtemp(prefix="pr5_verify_"))
    print(f"临时目录：{tmp}")
    try:
        # A/B 共用同一 settings（重建场景）
        settings, expected_ids = section_same_process(tmp)
        section_rebuild(tmp, settings, expected_ids)
        section_patch_cross_instance(tmp)
        section_feedback_weights(tmp)
        section_feedback_transaction(tmp)
        section_profile_commit(tmp)
        section_trends_inspirations(tmp)
    except Exception:  # noqa: BLE001 - 评审脚本：异常也要有可读输出
        print("\n[脚本异常]")
        traceback.print_exc()
        FAILED += 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n汇总：{PASSED} 通过 / {FAILED} 失败")
    if EVIDENCE:
        print("失败项：")
        for line in EVIDENCE:
            print(line)
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
