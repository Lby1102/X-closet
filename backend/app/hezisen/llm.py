"""文本模型客户端（OpenAI 兼容 /chat/completions）。

02：模型密钥在后端配置，前端永远拿不到。这里只做最薄的一层 HTTP 调用，
让意图路由（以及后续其它文本能力）能复用。密钥 / 地址 / 模型名都从
``app.core.config.Settings`` 取：

    XCLOSET_TEXT_API_KEY   为空 = 不调用模型，调用方应回退规则
    XCLOSET_TEXT_BASE_URL  默认 https://api.openai.com/v1
    XCLOSET_TEXT_MODEL     默认 gpt-4o-mini

不引入 ``openai`` SDK：项目已依赖 ``httpx``，直接 POST 更可控，也兼容国内
各类 OpenAI 兼容网关（智谱 / DeepSeek / 通义等）。
"""

from __future__ import annotations

import re

import httpx

from app.core.config import Settings

__all__ = ["chat_text", "extract_json_object"]


def extract_json_object(text: str) -> str:
    """从模型输出里抠出第一个 ``{...}``，容错 markdown 代码块与前后说明文字。"""
    if not text:
        return "{}"
    match = re.search(r"\{.*\}", text, re.S)
    return match.group(0) if match else text.strip()


async def chat_text(
    settings: Settings,
    *,
    system: str,
    user: str,
    temperature: float = 0.0,
) -> str:
    """调用文本模型，返回 ``choices[0].message.content``。

    未配置密钥或 HTTP 失败时抛异常，由调用方决定是否回退。
    """
    if not settings.text_api_key:
        raise RuntimeError("text_api_key 未配置")

    payload = {
        "model": settings.text_model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
    }
    async with httpx.AsyncClient(timeout=settings.text_timeout) as client:
        response = await client.post(
            f"{settings.text_base_url.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.text_api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()
        data = response.json()
    return data["choices"][0]["message"]["content"]
