from __future__ import annotations

import argparse
import asyncio
import logging
from typing import Any

from app.adapters import (DemoProfile, DemoTrends, DemoWardrobe,
                          FixedReviewStylist, LocalReview, RuleBasedStylist)
from app.job_store import JobStore
from app.processor import JobContext, plan_processor, recommendation_processor
from app.services import RecommendationService, WorkflowError
from app.weather import build_weather
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("xcloset.worker")


def build_handlers() -> dict[str, Any]:
    wardrobe = DemoWardrobe()
    service = RecommendationService(
        weather=build_weather(), wardrobe=wardrobe, profile=DemoProfile(), trends=DemoTrends(),
        stylist=FixedReviewStylist(RuleBasedStylist()), review=LocalReview(wardrobe),
    )
    recommendation = recommendation_processor(service)
    recommendation.review = service.review
    return {"recommendation": recommendation, "plan": plan_processor(service)}


async def process_one(store: JobStore, handlers: dict[str, Any], timeout: float) -> bool:
    row = store.claim_next()
    if row is None:
        return False
    job_id = row["job_id"]
    logger.info("claimed job_id=%s type=%s request_id=%s", job_id, row["type"], row["request_id"])
    handler = handlers.get(row["type"])
    if handler is None:
        store.fail(job_id, code="UNKNOWN_JOB_TYPE", message=f"没有注册任务处理器：{row['type']}")
        return True
    ctx = JobContext(
        user_id=row["user_id"], params=row["params"], job_id=job_id, job_type=row["type"],
        set_stage_fn=store.stage,
    )
    reviewer = getattr(handler, "review", None)
    review_calls_before = getattr(reviewer, "calls", 0)
    try:
        outcome = await asyncio.wait_for(handler(ctx), timeout=timeout)
        resources = []
        if row["type"] == "recommendation" and outcome.get("recommendation_id"):
            resource_id = outcome["recommendation_id"]
            resources.append(("recommendation", resource_id, outcome))
            service = getattr(handler, "service", None)
            snapshot = getattr(service, "weather_snapshots", {}).get((row["user_id"], resource_id))
            if snapshot is not None:
                resources.append(("weather_snapshot", resource_id, snapshot.model_dump(mode="json")))
        elif row["type"] == "plan" and outcome.get("plan_id"):
            resources.append(("plan", outcome["plan_id"], outcome))
            resources.extend(("outfit", day["outfit"]["outfit_id"], day["outfit"])
                             for day in outcome.get("days", []))
        store.succeed(
            job_id, result=outcome, warnings=ctx.warnings,
            additional_resources=resources,
        )
        logger.info("completed job_id=%s status=succeeded review_calls=%s",
                    job_id, getattr(reviewer, "calls", review_calls_before) - review_calls_before)
    except asyncio.TimeoutError:
        store.fail(job_id, code="TASK_TIMEOUT", message="任务执行超过时限。", retryable=True,
                   warnings=ctx.warnings)
        logger.warning("completed job_id=%s status=failed code=TASK_TIMEOUT", job_id)
    except WorkflowError as exc:
        store.fail(job_id, code=exc.code, message=exc.message, retryable=exc.retryable,
                   warnings=ctx.warnings)
        logger.warning("completed job_id=%s status=failed code=%s", job_id, exc.code)
    except Exception:
        logger.exception("processor failed job_id=%s", job_id)
        store.fail(job_id, code="UPSTREAM_FAILED", message="推荐任务执行失败。", retryable=True,
                   warnings=ctx.warnings)
    finally:
        if reviewer is not None:
            logger.info("review_receipt job_id=%s calls=%s", job_id,
                        getattr(reviewer, "calls", review_calls_before) - review_calls_before)
    return True


async def run(*, once: bool, interval: float, timeout: float) -> None:
    store = JobStore()
    handlers = build_handlers()
    logger.info("worker started backend=sqlite registered=%s", ",".join(sorted(handlers)))
    while True:
        stale = store.fail_stale(timeout_seconds=int(timeout))
        if stale:
            logger.warning("marked stale jobs failed count=%s", stale)
        did_work = await process_one(store, handlers, timeout)
        if once:
            return
        if not did_work:
            await asyncio.sleep(interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="X-Closet 独立任务 Worker")
    parser.add_argument("--once", action="store_true", help="只处理当前队列中的一个任务")
    parser.add_argument("--interval", type=float, default=0.5, help="空队列轮询间隔（秒）")
    parser.add_argument("--timeout", type=float, default=300, help="单个任务超时秒数")
    args = parser.parse_args()
    asyncio.run(run(once=args.once, interval=max(0.05, args.interval), timeout=max(1, args.timeout)))


if __name__ == "__main__":
    main()
