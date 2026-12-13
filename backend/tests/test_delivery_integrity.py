import asyncio
import threading
from unittest.mock import patch

import pytest

import support
from app.guozijun import images as image_module
from app.guozijun.jobs import JobContext


@pytest.mark.asyncio
async def test_decode_runs_off_event_loop_and_respects_capacity():
    with support.app_client(image_decode_concurrency=1) as (_, application):
        service = application.state.services.images
        loop_thread = threading.get_ident()
        seen = []
        original = image_module.validate_image

        def decode(content, limit):
            seen.append(threading.get_ident())
            return original(content, limit)

        with patch.object(image_module, "validate_image", decode):
            await asyncio.gather(*[service.add("u_1", support.PNG) for _ in range(3)])
        assert len(seen) == 3 and all(value != loop_thread for value in seen)


def test_checkpoint_survives_reload_without_changing_idempotency():
    from app.db.models import JobRow
    with support.app_client(job_backend="polling") as (client, app):
        image = support.upload_id(client)
        response = support.submit(client, "/api/v1/garments:analyze", {"image_id": image}, key="checkpoint")
        job_id = response.json()["data"]["job_id"]
        runner = app.state.services.jobs
        assert runner.claim(job_id)
        ctx = JobContext(user_id="u_1", params={"image_id": image}, job_id=job_id, job_type="garment_analysis", runner=runner)
        ctx.checkpoint(provider_task_id="provider-1", attempt=0)
        ctx.checkpoint(attempt=1)
        assert ctx.param("_progress") == {"provider_task_id": "provider-1", "attempt": 1}
        with app.state.db.session() as session:
            row = session.get(JobRow, job_id)
            assert row.params["_progress"]["provider_task_id"] == "provider-1"
        again = support.submit(client, "/api/v1/garments:analyze", {"image_id": image}, key="checkpoint")
        assert again.json()["data"]["job_id"] == job_id


def test_unexpected_job_error_keeps_provider_details_in_server_log(caplog):
    from app.guozijun.jobs import JobService

    detail = "synthetic-private-key SELECT private_table"
    with caplog.at_level("ERROR"):
        error = JobService._to_job_error(RuntimeError(detail))
    assert error.code == "TASK_FAILED"
    assert detail not in error.message
    assert detail in caplog.text


def test_dictionary_review_cannot_bypass_confirmed_wardrobe():
    from app.integration.xuyufei_review import ExternalReview
    with support.app_client() as (_, app):
        reviewer = ExternalReview(app.state.services.wardrobe)
        result = asyncio.run(reviewer.check("u_1", {"outfits": [{"garment_ids": ["missing"], "reason": ""}]}))
        assert not result.passed
