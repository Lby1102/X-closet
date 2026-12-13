"""Job handler: authorize local inputs, submit once, verify and store the result."""
from __future__ import annotations

from typing import Any

from app.core.errors import InvalidInput, NotFound
from app.db import repositories as repo
from app.shared.models import Category

from .errors import PersonInvalid, QualityFailed, TryonConfigurationError, TryonProviderError
from .provider import FashnProvider, ImageInput, MockProvider


def _decision(value: Any) -> bool:
    if isinstance(value, dict):
        value = value.get("ok", value.get("passed"))
    if type(value) is not bool:
        raise TryonProviderError("视觉检查未返回有效的布尔判定", retryable=False)
    return value


def build_handler(services, provider, inspector=None):
    """Register the returned async callable with jobs.register('tryon', handler)."""
    if provider == "fashn":
        provider = FashnProvider(services.settings)

    async def handler(ctx, user_id=None, outfit_id=None, person_image_id=None, garment_id=None):
        owner = ctx.user_id
        if user_id is not None and user_id != owner:
            raise InvalidInput("user_id 必须与当前任务归属一致")
        person_id = person_image_id or ctx.param("person_image_id")
        outfit_id = outfit_id or ctx.param("outfit_id")
        garment_id = garment_id if garment_id is not None else ctx.param("garment_id")
        if not person_id or not outfit_id:
            raise InvalidInput("试穿需要 outfit_id 和 person_image_id")
        if not callable(getattr(ctx, "checkpoint", None)):
            raise TryonConfigurationError("真实试穿需要 JobContext.checkpoint 持久化提交状态")
        if not callable(getattr(provider, "submit_for_job", None)) and not callable(getattr(provider, "submit", None)):
            raise TryonConfigurationError("未配置真实试穿 provider")
        if not isinstance(provider, MockProvider) and not all(callable(getattr(inspector, method, None)) for method in ("check_person", "check_result")):
            raise TryonConfigurationError("请配置 XCLOSET_VISION_API_KEY、XCLOSET_VISION_BASE_URL 和 XCLOSET_VISION_MODEL，并注入试穿视觉检查器")

        outfit = repo.get_outfit(services.db, owner, outfit_id)
        if outfit is None:
            raise NotFound("当前用户下不存在该搭配")
        for candidate_id in outfit.garment_ids:
            if garment_id is not None and garment_id != candidate_id:
                continue
            top = repo.get_garment(services.db, owner, candidate_id)
            if top is not None and top.tags.category == Category.top:
                break
        else:
            raise InvalidInput("试穿单品必须是该搭配中已保存的上衣")

        person = await services.images.get(owner, person_id)
        garment = await services.images.get(owner, top.image_id)
        progress = ctx.param("_progress", {})
        if progress.get("quality_failed"):
            raise QualityFailed("两次生成均未通过质量检查")
        saved = progress.get("result_image")
        if isinstance(saved, dict) and saved.get("tryon_id") and saved.get("image_id"):
            if saved["image_id"] == person_id:
                raise InvalidInput("试穿结果不能指向原人像")
            image = await services.images.get(owner, saved["image_id"])
            return {"tryon_id": saved["tryon_id"], "image_id": image.image_id, "image_url": image.image_url}
        task_id = progress.get("provider_task_id")
        if progress.get("submitting") and not task_id:
            raise TryonProviderError("上次提交后的任务编号未知，请核对供应商记录；不会自动重投", retryable=False)
        attempt = progress.get("attempt", 0)
        if type(attempt) is not int or attempt not in (0, 1):
            raise InvalidInput("试穿任务的重试次数无效")
        person_input = ImageInput(await services.images.content(owner, person_id), person.media_type)
        garment_input = ImageInput(await services.images.content(owner, top.image_id), garment.media_type)
        if inspector is not None and not task_id:
            ctx.set_stage("checking_person_image")
            if not _decision(await inspector.check_person(person_input.data)):
                raise PersonInvalid("人像不适合试穿")

        while True:
            result = None
            if not task_id:
                ctx.set_stage("calling_tryon_api")
                # If the process dies before it can record an ID, do not guess whether it was billed.
                ctx.checkpoint(submitting=True, attempt=attempt)
                submit = getattr(provider, "submit_for_job", None)
                result = (await submit(ctx, person_input, garment_input) if callable(submit)
                          else await provider.submit(person_input, garment_input))
                task_id = result.task_id
                if not task_id:
                    raise TryonProviderError("试穿提交未返回任务编号；请核对供应商记录", retryable=False)
                ctx.checkpoint(provider_task_id=task_id, attempt=attempt, submitting=False)
            if result is None or (result.result_bytes is None and result.result_url is None):
                ctx.set_stage("polling_tryon_api")
                result = await provider.poll(task_id)
            ctx.set_stage("checking_tryon_result")
            content = await provider.download_result(result)
            if content and content != person_input.data and (inspector is None or _decision(
                await inspector.check_result(person_input.data, garment_input.data, content)
            )):
                break
            if attempt == 1:
                ctx.checkpoint(quality_failed=True)
                raise QualityFailed("两次生成均未通过质量检查")
            attempt, task_id = 1, None
            ctx.checkpoint(attempt=1, provider_task_id=None, submitting=False)

        ctx.set_stage("saving_tryon_result")
        image = await services.images.add(owner, content, content_type=result.media_type)
        saved = {"tryon_id": repo.new_id("tryon"), "image_id": image.image_id, "image_url": image.image_url}
        ctx.checkpoint(result_image=saved)
        return saved

    return handler
