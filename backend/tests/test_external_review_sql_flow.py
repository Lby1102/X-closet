"""Offline integration of the real four-argument reviewer and unified SQL jobs.

Only draft generation is scripted. Wardrobe queries, review rules, API handlers,
job execution and saved recommendations use the supplied backend implementation.
Images are seeded directly: this suite does not validate upload or recognition.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.db import repositories as repo
from app.db.models import ImageRow, OutfitRow, RecommendationRow
from app.guozijun.bootstrap import build_services
from app.integration.xuyufei_review import ExternalReview
from app.shared.models import Candidate, RecommendationDraft

import support

USER = support.USER
OTHER = support.OTHER
REQUEST = {"city": "上海", "date": "2026-12-11", "scene": "commute"}
# A synthetic PNG seed; not an upload or recognition fixture.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2ioAAAAASUVORK5CYII="
)


class ScriptedStylist:
    def __init__(self):
        self.foreign_id = ""
        self.reject_rounds = 0
        self.calls = []

    async def propose(self, context, previous_issues=None):
        ids = sorted(item.garment_id for item in context["garments"])
        self.calls.append({
            "user_id": context["user_id"],
            "wardrobe_ids": ids.copy(),
            "profile_version": context["profile"].version,
            "trend_count": len(context["trends"]),
            "previous_issues": deepcopy(previous_issues),
        })
        if len(self.calls) <= self.reject_rounds:
            ids[-1] = self.foreign_id
        return RecommendationDraft(outfits=[{
            "garment_ids": ids,
            "reason": "SQL衣橱与真实复核定向验证",
        }])


def row_counts(services):
    with services.db.session() as session:
        return {
            "recommendations": session.scalar(select(func.count()).select_from(RecommendationRow)),
            "outfits": session.scalar(select(func.count()).select_from(OutfitRow)),
        }


def receipt(name, payload):
    directory = os.environ.get("XCLOSET_REVIEW_EVIDENCE_DIR")
    if directory:
        destination = Path(directory)
        destination.mkdir(parents=True, exist_ok=True)
        (destination / f"{name}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


def seed_image(services, user, label):
    image_id = f"img_sql_{user}_{label}"
    storage = services.images.storage
    key = storage.save(user_id=user, image_id=image_id, data=PNG, media_type="image/png")
    with services.db.session() as session:
        session.add(ImageRow(
            image_id=image_id, user_id=user, storage_key=key,
            image_url=storage.url_for(key), media_type="image/png", size_bytes=len(PNG),
        ))
    return image_id


@pytest.fixture
def sql_app(tmp_path, monkeypatch):
    # app.main creates a default app on import; isolate its environment as well
    # as the explicit Services below, without replacing imported factory functions.
    for key in tuple(os.environ):
        if key.startswith("XCLOSET_") and key != "XCLOSET_REVIEW_EVIDENCE_DIR":
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)  # Never load a developer's .env.
    env = {
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'default.db').as_posix()}",
        "MEDIA_ROOT": str(tmp_path / "default_uploads"),
        "PRESET_USERS": "u_1,u_2", "JOB_BACKEND": "inline",
        "WEATHER_FIXTURES": "hot", "REVIEW_BACKEND": "external",
        "REDIS_URL": "", "TEXT_API_KEY": "", "ROUTE_KEYWORD_ONLY": "true",
        "VISION_API_KEY": "", "VISION_BASE_URL": "", "VISION_MODEL": "",
    }
    for key, value in env.items():
        monkeypatch.setenv(f"XCLOSET_{key}", value)
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{(tmp_path / 'flow.db').as_posix()}",
        media_root=str(tmp_path / "uploads"), preset_users="u_1,u_2",
        job_backend="inline", weather_fixtures="hot", review_backend="external",
        redis_url="", text_api_key="", route_keyword_only=True,
        vision_api_key="", vision_base_url="", vision_model="",
    )
    stylist = ScriptedStylist()
    services = build_services(settings, start_worker=False, stylist=stylist)
    from app.main import create_app

    application = create_app(settings, services=services, start_worker=False)
    try:
        with TestClient(application) as client:
            ids = [support.add_garment(
                client, seed_image(services, USER, category), category=category,
                color="white", warmth="light", style_tags=["minimal"],
            ) for category in ("top", "bottom", "shoes")]
            foreign = support.add_garment(
                client, seed_image(services, OTHER, "shoes"), category="shoes", user=OTHER,
            )
            unconfirmed = seed_image(services, USER, "unconfirmed")
            stylist.foreign_id = foreign
            yield client, services, stylist, ids, foreign, unconfirmed
    finally:
        services.close()


def test_factory_forwards_stylist_to_registered_handler(sql_app):
    client, services, stylist, *_ = sql_app
    assert services.recommendation.stylist is stylist
    assert services.recommendation.review is services.review
    assert services.recommendation.wardrobe.wardrobe is services.wardrobe
    assert isinstance(services.review, ExternalReview)
    assert services.review.wardrobe is services.wardrobe
    health = client.get("/healthz").json()
    assert health["handlers"]["recommendation"] == "tangruibin"
    assert health["assembly"]["review"].endswith("ExternalReview")
    receipt("assembly", {
        "review_backend": services.settings.review_backend,
        "job_backend": services.settings.job_backend,
        "database_dialect": services.db.engine.dialect.name,
        "same_wardrobe_instance": True,
        "supplied_stylist_used": True,
        "healthz": health,
    })


def test_four_argument_review_uses_confirmed_sql_wardrobe(sql_app):
    client, services, _stylist, ids, foreign, unconfirmed = sql_app
    module = services.review.module
    assert list(inspect.signature(module.check).parameters) == [
        "user_id", "draft", "weather", "profile"
    ]
    draft = {"outfits": [{"garment_ids": sorted(ids), "reason": "本人已确认衣物"}]}
    rejected_draft = deepcopy(draft)
    rejected_draft["outfits"][0]["garment_ids"][-1] = foreign

    async def check():
        weather = (await services.weather.get(REQUEST["city"], REQUEST["date"])).model_dump(mode="json")
        profile = (await services.memory.get(USER)).model_dump(mode="json")
        # The direct public API can consume WardrobeService's Pydantic garments.
        with module.wardrobe.using_confirmed_wardrobe_loader(services.wardrobe.list):
            wardrobe = await module.wardrobe.load_confirmed_wardrobe(USER)
            passed = await module.check(USER, draft, weather, profile)
            denied = await module.check(USER, rejected_draft, weather, profile)
        return wardrobe, weather, profile, passed, denied

    wardrobe, weather, profile, passed, denied = asyncio.run(check())
    listed = client.get("/api/v1/garments", headers=support.headers()).json()["data"]["items"]
    assert sorted(item["garment_id"] for item in listed) == sorted(ids)
    assert sorted(item.garment_id for item in wardrobe) == sorted(ids)
    assert unconfirmed not in [item["image_id"] for item in listed]
    assert passed.passed and passed.issues == []
    assert not denied.passed
    assert {issue.garment_id for issue in denied.issues} == {foreign}
    tags = {"tags": {"category": "top", "color": "white"}}
    cross_user_http = [
        client.patch(f"/api/v1/garments/{foreign}", headers=support.headers(), json=tags).status_code,
        client.patch(f"/api/v1/garments/{ids[0]}", headers=support.headers(OTHER), json=tags).status_code,
    ]
    assert cross_user_http == [404, 404]
    receipt("review-pass-reject", {
        "call": "review.check(user_id, draft, weather, profile)",
        "user_id": USER, "weather": weather, "profile": profile,
        "pass": {"draft": draft, "result": passed.model_dump(mode="json")},
        "reject": {"draft": rejected_draft, "result": denied.model_dump(mode="json")},
        "wardrobe_sql_ids": sorted(ids), "api_ids": sorted(item["garment_id"] for item in listed),
        "other_user_confirmed_garment_id": foreign,
        "unconfirmed_image_excluded": True, "cross_user_http_statuses": cross_user_http,
    })


def test_recommendation_preserves_partial_candidate_search_warnings(sql_app, monkeypatch):
    client, services, stylist, ids, _foreign, reference_image_id = sql_app
    observed = {}

    async def search_with_partial_warning(user_id, image_id, limit=10):
        observed.update(user_id=user_id, image_id=image_id, limit=limit)
        return [Candidate(garment_id=ids[0], image_url="/media/example.png", score=0.9)], [
            "VECTOR_PARTIAL: garment vectors missing"
        ]

    monkeypatch.setattr(services.closet, "search_with_warnings", search_with_partial_warning)
    payload = {**REQUEST, "reference_image_id": reference_image_id}
    response = support.submit(client, "/api/v1/recommendations", payload, key="partial-candidate")
    assert response.status_code == 202, response.text
    job = support.wait_job(client, response.json()["data"]["job_id"])

    assert observed == {"user_id": USER, "image_id": reference_image_id, "limit": 10}
    assert job["status"] == "succeeded", job
    assert "VECTOR_PARTIAL: garment vectors missing" in job["result"]["warnings"]
    assert stylist.calls[0]["wardrobe_ids"] == sorted(ids)


def test_next_recommendation_reads_profile_after_memory_job(sql_app):
    client, services, stylist, _ids, _foreign, _reference_image_id = sql_app
    first = support.submit(client, "/api/v1/recommendations", REQUEST, key="before-feedback")
    assert first.status_code == 202, first.text
    first_job = support.wait_job(client, first.json()["data"]["job_id"])
    assert first_job["status"] == "succeeded", first_job

    outfit_id = first_job["result"]["outfits"][0]["outfit_id"]
    feedback = client.post(
        "/api/v1/feedback",
        headers={**support.headers(), "Idempotency-Key": "feedback-profile-refresh"},
        json={"outfit_id": outfit_id, "action": "like"},
    )
    assert feedback.status_code == 201, feedback.text
    memory_job = support.wait_job(client, feedback.json()["data"]["memory_job_id"])
    assert memory_job["status"] == "succeeded", memory_job
    updated_version = memory_job["result"]["profile_version"]

    second = support.submit(client, "/api/v1/recommendations", REQUEST, key="after-feedback")
    assert second.status_code == 202, second.text
    second_job = support.wait_job(client, second.json()["data"]["job_id"])
    assert second_job["status"] == "succeeded", second_job
    assert stylist.calls[-1]["profile_version"] == updated_version


def test_trend_failure_degrades_to_wardrobe_recommendation(sql_app, monkeypatch):
    client, services, stylist, _ids, _foreign, _reference_image_id = sql_app

    async def fail_search(*_args, **_kwargs):
        raise RuntimeError("simulated trend outage")

    monkeypatch.setattr(services.trends, "search_with_warnings", fail_search)
    response = support.submit(client, "/api/v1/recommendations", REQUEST, key="trend-degraded")
    assert response.status_code == 202, response.text
    job = support.wait_job(client, response.json()["data"]["job_id"])

    assert job["status"] == "succeeded", job
    assert stylist.calls[0]["trend_count"] == 0
    assert any(warning.startswith("TREND_UNAVAILABLE") for warning in job["result"]["warnings"])


def test_trend_search_failure_keeps_details_out_of_recommendation_job(sql_app, monkeypatch, caplog):
    client, services, stylist, _ids, _foreign, _reference_image_id = sql_app
    detail = "synthetic-trend-detail credential=pr13-test-only SELECT trend_cases"

    async def fail_search(*_args, **_kwargs):
        raise RuntimeError(detail)

    monkeypatch.setattr(services.trends, "search", fail_search)
    with caplog.at_level("WARNING", logger="app.liuboyuan.trends"):
        response = support.submit(client, "/api/v1/recommendations", REQUEST, key="trend-sanitized")
        assert response.status_code == 202, response.text
        job = support.wait_job(client, response.json()["data"]["job_id"])

    assert job["status"] == "succeeded", job
    assert stylist.calls[0]["trend_count"] == 0
    assert "TREND_SEARCH_FAILED: 趋势暂不可用，本次推荐不使用趋势案例。" in job["result"]["warnings"]
    assert "synthetic-trend-detail" not in json.dumps(job, ensure_ascii=False)
    assert "pr13-test-only" not in json.dumps(job, ensure_ascii=False)
    assert detail in caplog.text


def run_job(sql_app, reject_rounds, name):
    client, services, stylist, ids, foreign, tryon_image_id = sql_app
    stylist.reject_rounds = reject_rounds
    before = row_counts(services)
    response = support.submit(client, "/api/v1/recommendations", REQUEST, key=name)
    assert response.status_code == 202, response.text
    job_id = response.json()["data"]["job_id"]
    job = support.wait_job(client, job_id)
    calls = services.review.calls
    assert len(stylist.calls) == len(calls) == min(reject_rounds + 1, 2)
    assert stylist.calls[0]["previous_issues"] is None
    assert all(call["backend"] == "xuyufei-review" for call in calls)
    assert all(call["wardrobe_ids"] == sorted(ids) for call in stylist.calls)
    for call in calls[:reject_rounds]:
        assert not call["passed"]
        assert {issue["garment_id"] for issue in call["issues"]} == {foreign}
    if reject_rounds:
        assert stylist.calls[1]["previous_issues"] == calls[0]["issues"]
    record = {
        "request": REQUEST, "submit_http_status": response.status_code,
        "job": job, "review_calls": deepcopy(calls), "stylist_calls": deepcopy(stylist.calls),
        "sql_rows_before": before,
    }
    if reject_rounds == 2:
        assert job["status"] == "failed", job
        assert job["error"]["code"] == "NO_VALID_OUTFIT", job
        assert job["result"] is None
        assert row_counts(services) == before
        assert services.recommendation.recommendations == {}
        assert services.recommendation.weather_snapshots == {}
        record["not_saved"] = True
    else:
        assert job["status"] == "succeeded", job
        assert calls[-1]["passed"] and calls[-1]["issues"] == []
        result = job["result"]
        recommendation_id = result["recommendation_id"]
        fetched = client.get(f"/api/v1/recommendations/{recommendation_id}", headers=support.headers())
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["data"] == result
        saved = repo.get_recommendation(services.db, USER, recommendation_id)
        assert saved.model_dump(mode="json") == result
        with services.db.session() as session:
            saved_row = session.get(RecommendationRow, recommendation_id)
            actual_weather = asyncio.run(
                services.weather.get(REQUEST["city"], REQUEST["date"])
            ).model_dump(mode="json")
            assert saved_row.weather_snapshot == actual_weather
        assert repo.get_recommendation(services.db, OTHER, recommendation_id) is None
        assert len(result["outfits"]) == 1
        outfit = result["outfits"][0]
        assert sorted(outfit["garment_ids"]) == sorted(ids)
        assert set(calls[-1]["garment_ids"]) == set(outfit["garment_ids"])
        assert repo.get_outfit(services.db, USER, outfit["outfit_id"]).model_dump(mode="json") == outfit
        assert repo.get_outfit(services.db, OTHER, outfit["outfit_id"]) is None
        for garment_id in outfit["garment_ids"]:
            assert repo.get_garment(services.db, USER, garment_id).garment_id == garment_id
            assert repo.get_garment(services.db, OTHER, garment_id) is None

        feedback = client.post(
            "/api/v1/feedback",
            headers={**support.headers(), "Idempotency-Key": f"feedback-{name}"},
            json={"outfit_id": outfit["outfit_id"], "action": "like"},
        )
        assert feedback.status_code == 201, feedback.text
        tryon = support.submit(
            client,
            "/api/v1/tryons",
            {
                "person_image_id": tryon_image_id,
                "outfit_id": outfit["outfit_id"],
                "garment_id": next(
                    garment_id for garment_id in outfit["garment_ids"]
                    if repo.get_garment(services.db, USER, garment_id).tags.category == "top"
                ),
            },
            key=f"tryon-{name}",
        )
        assert tryon.status_code == 202, tryon.text
        assert tryon.json()["data"]["job_id"]
        assert row_counts(services) == {"recommendations": before["recommendations"] + 1,
                                       "outfits": before["outfits"] + 1}
        denied = [
            client.get(f"/api/v1/recommendations/{recommendation_id}", headers=support.headers(OTHER)).status_code,
            client.get(f"/api/v1/jobs/{job_id}", headers=support.headers(OTHER)).status_code,
        ]
        assert denied == [404, 404]
        record["readback"] = {
            "http_recommendation": fetched.json()["data"],
            "sql_recommendation": saved.model_dump(mode="json"),
            "weather_snapshot": saved_row.weather_snapshot,
            "sql_outfit": outfit, "garment_ids": sorted(ids),
            "cross_user_http_statuses": denied, "sql_other_user_returns_none": True,
        }
    record["sql_rows_after"] = row_counts(services)
    receipt(name, record)


def test_direct_pass_job_is_saved_and_readable(sql_app):
    run_job(sql_app, 0, "direct-pass")


def test_reject_then_revise_job_saves_only_accepted_outfit(sql_app):
    run_job(sql_app, 1, "revise-pass")


def test_two_rejections_fail_job_without_saving(sql_app):
    run_job(sql_app, 2, "two-rejections")


def test_recommendation_rows_roll_back_if_job_success_commit_fails(sql_app):
    """业务行与 Job 成功状态共用事务，写入失败不能留下孤立推荐。"""
    client, services, _stylist, ids, _foreign, _unconfirmed = sql_app
    before = row_counts(services)

    async def handler(ctx):
        def persist(session):
            repo.save_recommendation_in_session(
                session,
                ctx.user_id,
                [(ids, "原子提交故障注入")],
                weather_snapshot={"apparent_temp_c": 32},
            )
            raise RuntimeError("模拟写入 Job 成功结果前失败")

        ctx.defer_success(persist)
        return {"not_committed": True}

    services.jobs.register("recommendation", handler)
    response = support.submit(client, "/api/v1/recommendations", REQUEST, key="atomic-failure")
    assert response.status_code == 202, response.text
    job = support.wait_job(client, response.json()["data"]["job_id"])
    assert job["status"] == "failed", job
    assert job["result"] is None
    assert row_counts(services) == before
