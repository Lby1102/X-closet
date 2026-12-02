# X-Closet 推荐复核

本分支实现 `review.check(user_id, draft, weather, profile)`，供唐睿彬的推荐编排和郭子骏的多日规划调用。它是 Python 内部函数，不是新的 HTTP 接口，也不接收第五个衣橱参数。

## 当前范围

- 按 `user_id` 通过启动时注册的适配器查询该用户的**已确认衣橱**。
- 拦截草案中不存在于该衣橱的 `garment_id`。
- 检查 `profile.explicit.avoid_tags`，兼容 `style_tags` 为字符串或字符串数组。
- 检查可由 v1 标签明确判断的天气冲突：高温与 `warm`、低温与轻薄上衣/下装/连衣裙/外套；降雨只在衣物明确标记 `waterproof=false` 或 `water_resistant=false` 时拒绝，不把缺失字段当成事实。
- 返回 Pydantic `ReviewResult`，序列化后严格为 `{passed, issues}`。

视觉语言模型复核尚未在本地样例中伪造。当前 v1 输入只有单品 ID、天气和画像；真正接入图片复核时应在同一结果模型后增加已确认的视觉适配器，不改变唐侧四参数调用。

## 接入真实衣橱

应用启动时注册一个只返回指定用户已确认衣物的同步或异步函数：

```python
from review import configure_confirmed_wardrobe_loader
from app.closet import list_confirmed_garments

configure_confirmed_wardrobe_loader(list_confirmed_garments)
```

适配器接收一个 `user_id`，返回形如 `[{"garment_id": "...", "tags": {...}}]` 的记录。它必须在查询层完成用户隔离和“已确认”过滤；`review.check` 不会接收或信任推荐方传入的衣橱列表。

## 本地 A/B 验证

在 `backend/xuyufei-review` 目录运行（Python 3.10+，Pydantic 2.9 至 2.x，与推荐模块一致）：

```powershell
python -m unittest discover -s tests -v
python scripts/run_contract.py
```

`run_contract.py` 使用 `docs/contracts/review-check/review-check.v1.json` 的合成衣橱配置适配器，只是本地联调替身，不是数据库连接。它逐例打印实际返回值和 expected 对比；内部 Python 调用没有 HTTP `request_id`。

B 例应先得到 `g_fx_missing` 的拒绝，再由推荐方换回 `g_fx_shoes`，最多重新调用一次；第二次仍失败由推荐任务返回 `NO_VALID_OUTFIT`，不由 `review.check` 返回。

## 唐侧复测（无需改推荐模块）

从团队仓库拉取本分支，在 `backend/xuyufei-review` 运行 `python -m unittest discover -s tests -p test_recommendation_flow.py -v`。三项测试通过 `RecommendationService(review=review, ...)` 使用相邻的唐侧编排源码和实际的 Pydantic 类型，不走默认的 `LocalReview`。衣橱、草案均为合成样例；保存检查使用推荐服务自己的内存记录，不是数据库或线上验收。

- A：仅复核一次，保存已通过的衣物组合。
- B → A：首次返回 `g_fx_missing` 给生成方；换回 `g_fx_shoes` 后才保存一次。
- B → B：两次拒绝，推荐方返回 `NO_VALID_OUTFIT`，不保存。

正式接入时让 `review` 包可被应用导入，在应用启动时为复核注册同一套按用户隔离的已确认衣橱查询，并在创建推荐服务时传 `review=review`；仅检出分支不会自动改变推荐 API 的默认装配。复测后请回传运行的提交号、三项结果或首条报错，并说明是否已接入实际启动配置。
