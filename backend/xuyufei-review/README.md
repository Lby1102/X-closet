# X-Closet 推荐复核

提供可直接调用的异步函数 `await review.check(user_id, draft, weather, profile)`，供唐睿彬的推荐编排和多日规划消费。它是 Python 内部调用，衣橱通过 loader 查询，不增加第五个参数。

## main@1240ec0 的最小接法

本次基线为 `1240ec0b0c5af2dc2f6aacdf2bb231364700d85f`。让 `backend/xuyufei-review` 和 `backend` 可被 Python 导入；在应用现有容器创建后注册 **同一个** `services.wardrobe.list`：

```python
import review
from app.liuboyuan.container import build_services

# 独立验证时创建一次；接入已有应用时直接复用它已经创建的 services。
services = build_services(users=("u_demo",))
review.configure_confirmed_wardrobe_loader(services.wardrobe.list)

# 放在调用方的 async 函数中：
result = await review.check(
    user_id="u_demo",
    draft={"outfits": [{"garment_ids": garment_ids, "reason": "本次搭配"}]},
    weather={"apparent_temp_c": 23, "rain_probability": 10, "wind_kph": 8},
    profile={"explicit": {"liked_styles": ["casual"], "avoid_tags": []}},
)
payload = result.model_dump(mode="json")
```

`garment_ids` 来自该用户已确认入库后的衣橱。**接入已有服务时不要为复核再调用一次 `build_services()`**，否则会得到另一个空的内存衣橱。当前容器的 API 与 closet 已复用其 wardrobe；复核也注册这一实例即可。

当前 main 中 `WardrobeService.create(user_id, image_id, tags)` 在用户确认后写入，`list(user_id)` 只列本人已创建的衣物；仅上传图片不会生成衣物。注册的同步或异步 loader 只接收 `user_id`，返回含 `garment_id`、`tags` 的 dict 或 Pydantic 记录，并由查询端保证本人且已确认。缺少 loader 会明确报错，不会默认放行。

调用返回 Pydantic `ReviewResult`，序列化严格为：

```json
{"passed": true, "issues": []}
```

或：

```json
{"passed": false, "issues": [{"garment_id": "不属于本人已确认衣橱的ID", "reason": "当前用户的已确认衣橱中没有这件单品，请从该衣橱选择替代单品。"}]}
```

应用启动时设置默认 loader。需要为临时任务绑定不同实例时，用已有的上下文管理器；它通过 ContextVar 隔离并发调用，退出时恢复原绑定：

```python
from review.wardrobe import using_confirmed_wardrobe_loader

with using_confirmed_wardrobe_loader(services.wardrobe.list):
    result = await review.check(user_id, draft, weather, profile)
```

后续统一 SQL 后端只需在其实际装配处绑定同一用户衣橱查询，返回上述记录；应按用户查询并筛选已确认数据。四参数接口保持不变。真实 SQL 配置、会话生命周期和调用记录待统一后端接入时核验，本轮不以 main 的内存仓储代替它们。

## 当前规则范围

- 拦截不在本人已确认衣橱中的 `garment_id`，不泄露他人标签。
- 检查 `profile.explicit.avoid_tags`，兼容标签中的 `style_tags` 字符串和字符串数组。
- 检查 v1 标签能明确判断的天气冲突：高温与 `warm`、低温与轻薄上衣/下装/连衣裙/外套；降雨只在明确标记 `waterproof=false` 或 `water_resistant=false` 时拒绝，缺失字段不作事实判断。
- 视觉模型复核尚未接入；规则通过不等于视觉搭配复核或试穿成图质检通过。

## 独立验证和回执

Python 3.10+、Pydantic `>=2.9,<3`。在 `backend/xuyufei-review` 目录运行：

```powershell
python -m unittest discover -s tests -v
python -m unittest discover -s docs/contracts/review-check -p test_fixture.py -v
python scripts/run_contract.py
python scripts/run_shared_wardrobe.py --output shared-wardrobe-receipt.json
```

`run_contract.py` 使用协议 JSON 中的合成衣橱，只验证 A/B 约定。

`run_shared_wardrobe.py` 直接创建 main 现有的一个 `Services`，通过其确认入库 API 准备两用户衣物，再把同一 `services.wardrobe.list` 接入实际 `review.check`。A 用本人三件，B 将其中一件换成另一用户的真实入库 ID。JSON 保存完整输入、实际/预期结果、确认入库和衣橱查询的原始回执、loader 查询记录、跨用户 404 以及各项检查；失败时进程返回非零状态。随机生成的 garment_id 每次运行不同，以该次回执为准。

验证使用合成 1 像素 PNG、手动指定标签、内存图片/衣橱、固定天气和进程内调用，不经过识别模型、HTTP、SQL 或 Worker。它证明主线已有衣橱能与复核共享同一数据源；上传→识别→手动确认→刷新回查的真实后端联测按第二步另行验收。

两套 main 旧模块使用不同目录下的同名 `app` 包，因此同源衣橱脚本与旧推荐编排 unittest 分别在独立进程运行，不把两套 `app` 导入混在一个进程中。

## 推荐装配状态与已有编排证据

当前 main 旧推荐入口仍为 `backend/tangruibin-recommendation/app/main.py`，默认直接创建 `RecommendationService()`，继续使用 Demo 依赖和 `LocalReview`。本次独立模块交付不改变它的启动配置。

推荐已有的 `build_recommendation_service(..., review=...)` 位于 `backend/tangruibin-recommendation/app/integrations.py`。后续在统一入口实际创建推荐服务时显式传入本 `review` 模块，并将复核 loader 绑定到推荐使用的同一衣橱实例；仅检出分支或把代码放入仓库不能证明已启用。

现有 `test_recommendation_flow.py` 通过 `RecommendationService(review=review, ...)` 验证 A 一次通过才保存、B→A 修订后保存、B→B 返回 `NO_VALID_OUTFIT` 且不保存；衣橱和保存记录均为内存合成样例。唐的原三项独立复测及迁移/ID 回查反馈已有历史记录，无需重复催测。本轮新增交付是 main 基线上的独立接口、同源衣橱接法与 A/B 实测回执；#4 继续 Draft，实际统一服务启用待装配提交与运行记录确认。
