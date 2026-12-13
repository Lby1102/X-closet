# 推荐数据接口交接、历史 PostgreSQL 验收与趋势告警脱敏

当前同步基线为 `origin/main@4d17b103d061f3657457ed1d1f8e5c354715f2ef`（2026-12-13，PR #18 合入后）。本 PR 包含接口交接文档、趋势查询失败 warning 脱敏及其回归测试。推荐侧继续复用现有装配，数据库沿用现有迁移。

## 历史验收基线

以下 PostgreSQL 回执来自 2026-12-12 的 `main@8fd44a866be1acae78b0e6f91e304df4aff5d0ea`（PR #10 合入后），用于保留当时的验收证据。`355 passed, 1 skipped`、联合验收 14/14、专项 4/4 均对应这一历史版本。当前分支的复测结果单独记录在本文末尾。

历史版本使用 `HashImageEmbedder`，推荐适配器当时只调用 `closet.search(...)`，会丢失部分向量缺失 warning。后续主线已经更新以下行为。

| 主线变更 | `4d17b10` 下的当前行为 |
| --- | --- |
| PR #15（`8f82fb4`） | 推荐优先调用 `WardrobeServiceAdapter.search_with_warnings(...)`，把候选检索 warning 追加到推荐结果，兼容只提供 `search(...)` 的旧实现。 |
| PR #16（`158e39c`、`26ed133`） | 图像 Embedding 可配置 `hash` 或本地 `clip`，默认 `hash`。显式选择 CLIP 后，模型加载/推理失败会报错，由现有检索层处理降级。 |
| 本 PR 的趋势查询脱敏 | `TrendsService.search_with_warnings(...)` 失败时返回固定安全文案，原始异常详情保留在服务端日志。 |

## PostgreSQL 启动与历史验收步骤

API 和独立 Worker 使用同一个 `XCLOSET_DATABASE_URL` 和可共享的 `XCLOSET_MEDIA_ROOT`。本地测试用 `pgvector/pgvector:pg16`，PostgreSQL `16.16`，`vector` 扩展 `1.0.0`。数据库需支持 `vector`，且迁移账号可安装扩展，或由管理员预先安装。

在隔离测试库上，从 `backend/` 执行（连接串通过环境变量传入，不把凭据写入仓库或日志）：

```bash
export XCLOSET_REVIEW_BACKEND=external XCLOSET_JOB_BACKEND=inline
python scripts/verify_postgres.py --user u_handoff_check --other u_handoff_other
XCLOSET_TEST_POSTGRES_URL="$XCLOSET_DATABASE_URL" python scripts/verify_postgres.py --data-handoff
XCLOSET_TEST_POSTGRES_URL="$XCLOSET_DATABASE_URL" \
  XCLOSET_DATABASE_URL=sqlite:///:memory: XCLOSET_JOB_BACKEND=inline \
  XCLOSET_REVIEW_BACKEND=sql XCLOSET_REVIEW_SCENARIO_STYLIST=false \
  python -X utf8 -m pytest -q -rs
```

`verify_postgres.py` 会对目标库执行 `python -m alembic upgrade head`、`python -m alembic check`，再跑联合验收。专项用例需要测试账号能创建独立临时数据库，不使用生产库。全量命令有部分用例使用临时 SQLite；设置 `XCLOSET_TEST_POSTGRES_URL` 后另有真 PostgreSQL 用例参与。

| 范围 | 2026-12-12 对 `main@8fd44a8` 的历史实测 |
| --- | --- |
| 空库迁移 | `0001`（业务表）→ `0002`（衣橱向量）→ `0003`（趋势案例）；`alembic check` 通过，无待生成迁移。 |
| 同库与用户隔离 | 联合验收 14/14：确认前不进衣橱，确认后查询、推荐、`ExternalReview` 使用同一份 SQL 衣橱；另一用户查询不到、复核拒绝。 |
| 偏好、反馈、记忆 | PostgreSQL 专项 4/4：偏好经重建应用仍可读取；同一用户重复反馈得到原 ID 和原记忆 Job；失败时反馈、Job、幂等记录一起回滚；成功记忆 Job 返回版本 `1`，画像版本、标签权重和显式禁忌可回查；跨用户 Job 返回 404；两个连接竞争写入只允许一个版本更新成功。 |
| 向量、趋势 | 真 PostgreSQL 用例验证两个独立连接共享向量、品类变更和用户/模型隔离；趋势案例跨实例持久化、来源与图片组合去重、按场景季节查询；喜好图另有去重和回查验证。 |
| 全量回归 | `355 passed, 1 skipped`。跳过的是验证外部复核器缺失时的行为，该历史版本已包含该模块。 |

上述 14 项历史验收使用进程内任务。独立 API/Worker 的固定三场景历史回执见[已合入的联合回执](复核接入联合验收回执-2026-12-11.md)。

## 睿彬接入：直接复用 Services

已有装配：[推荐依赖](../app/tangruibin/integrations.py)、[推荐适配器](../app/tangruibin/adapters.py)、[共享模型](../app/shared/models.py)。下面是内部异步调用，样例中的 ID、图片和响应为合成数据；不是 HTTP 路由，也不包 `data` 或 `request_id`。

### 衣橱与参考图候选

- `await services.wardrobe.list(user_id)` → 本人已确认的 `Garment[]`（`garment_id`、`image_id`、`image_url`、`tags`）。无已确认衣物返回 `[]`；推荐层报 `WARDROBE_EMPTY`。
- `await services.closet.search(user_id, image_id, limit=10)` → `Candidate[]`，每品类取前 `limit` 件，限制在 `1–50`。同一品类分数降序、同分按 ID；推荐侧再与天气/禁忌筛选结果取交集。参考图必须已上传且归本人所有。

```json
[{"garment_id":"gar_example","image_url":"/media/u_example/img_example.png","score":1.0}]
```

失败样例（异常字段，不是返回字典）：`{ "code": "IMAGE_NOT_FOUND", "status_code": 404 }`（参考图不存在或不归本人）；向量上游故障抛 `UPSTREAM_FAILED`，可重试。HTTP 提交推荐时会先校验参考图归属，找不到直接返回 404、不创建任务。若已创建任务后发生检索错误，推荐层加 `REFERENCE_SEARCH_UNAVAILABLE` warning，再使用其他合规衣物。

当前推荐链路优先使用 `await services.closet.search_with_warnings(user_id, image_id, limit=10)` → `(items, warnings)`。PR #15 已将 `WardrobeServiceAdapter` 和推荐编排接通，部分向量缺失等 warning 会进入推荐 Job 的 `result.warnings`。旧适配实现仅提供 `search(...)` 时仍可返回候选列表。

### 画像与反馈

`await services.memory.get(user_id)` → `Profile`。新用户无反馈时版本为 `0`；显式禁忌优先，喜好图最多最近 3 张。反馈提交后，以返回的 `memory_job_id` 轮询 `GET /api/v1/jobs/{job_id}`，待 `succeeded` 再按新画像结果验收。该调用不接受前端自报的其他用户 ID，调用方使用统一鉴权得出的用户。

```json
{
  "explicit":{"liked_styles":["minimal"],"avoid_tags":["red"]},
  "learned_weights":{"minimal":1.0,"red":0.0},
  "inspiration_image_urls":[],
  "version":1
}
```

失败样例：SQL 画像/偏好读取抛异常时，推荐 Job 失败并返回 `error.code=UPSTREAM_FAILED`、`error.retryable=true`，不保存推荐。只有喜好图片读取失败时允许返回空图列表。HTTP 反馈成功 `201` 的包装示例：

```json
{"data":{"feedback_id":"fb_example","memory_job_id":"job_memory_example"},"request_id":"req_example"}
```

### 趋势案例

`await services.trends.search(scene, season, limit=3, user_id=user_id)` → `TrendCase[]`。推荐统一使用 `await services.trends.search_with_warnings(scene, season, limit=3, user_id=user_id)` → `(items, warnings)`，必须传当前用户，不依赖演示用户默认值。适配后的 `Trend` 保留 `summary`、`image_url`、`source_url`、`tags`；原始案例的 `case_id`、`style`、`scene`、`season` 不传给推荐模型。当前无匹配返回 `([], [])`。本 PR 将查询失败的返回固定为 `([], ["TREND_SEARCH_FAILED: 趋势暂不可用，本次推荐不使用趋势案例。"])`，推荐继续并保留该 warning。异常栈仍由服务端日志记录，日志需按敏感运维信息管理。

```json
[{
  "summary":"纯色轻薄通勤搭配",
  "image_url":"https://example.invalid/look.png",
  "source_url":"https://example.invalid/trends",
  "tags":["minimal"]
}]
```

## 当前配置、风险与验收边界

- PostgreSQL 衣橱向量使用 `PgGarmentVectorStore`，列宽 `512`，按用户、品类、模型隔离。SQLite 使用进程内存向量。
- PR #16 已提供本地 CLIP。API/Worker 均可设置 `XCLOSET_EMBEDDING_PROVIDER=clip`、`XCLOSET_EMBEDDING_DEVICE=cpu`，使用固定版本的 `openai/clip-vit-base-patch32`，输出归一化 512 维向量。默认 provider 仍为 `hash`。CLIP 加载/推理失败会报错，向量缺失或检索降级需核对 warning。安装、健康检查和补建步骤见[本地 CLIP 文档](local-clip.md)。
- 切换模型时统一 API/Worker 配置，停止旧模型写入，并按用户运行 `scripts/reindex_garments.py` 补建索引。当前模型切换沿用 512 维表结构，需逐项核对补建结果。模型首次加载会下载公开权重，图片在本机编码。
- `trend_cases` 已持久化，当前按场景、季节及新旧程度查询。文本语义检索仍需配置文本 Embedding、案例向量列与历史回填。真实采集通过 `TREND_SOURCES` 配置经授权的来源，缺失时返回 `TREND_SOURCES_MISSING`，默认抽取仍为规则实现。
- `XCLOSET_VISION_API_KEY`、`XCLOSET_VISION_BASE_URL`、`XCLOSET_VISION_MODEL` 用于视觉识别。图片由 `LocalDiskStorage` 写入共享媒体目录并通过 `/media` 提供，主线上传链路已包含图片容器校验与像素解码。真实照片语义质量、跨机器部署、对象存储与访问控制、真实试穿/成图质检需各自的专项验收。
- 本 PR 的运行时代码范围为趋势查询失败 warning 脱敏。固定文案会替换原先包含异常明细的 warning，消费方应按 `TREND_SEARCH_FAILED` 前缀识别。服务端日志仍包含原始异常详情。

原交接提出的独立 API/Worker 同库联调可继续按需核对候选、画像版本、趋势降级，以及通过保存、修订一次后保存、两次拒绝不落库三种场景。PR #15/#16 已提供的行为以本文当前接口与配置说明为准。PR13 的合入时机由仓库负责人决定。

## 2026-12-13 本 PR 定向回归

基于 `4d17b10` 同步后的 PR13，在独立 Python 3.12 环境和 PR13 专用临时 `pgvector/pgvector:pg16` 容器中执行。PostgreSQL `16.16`、`vector` `1.0.0`，空库迁移至 `0003`，`alembic check` 通过。测试数据库连接仅通过进程环境传入。

设置 `XCLOSET_TEST_POSTGRES_URL` 为该隔离库，从 `backend/` 执行以下定向用例。

```bash
XCLOSET_DATABASE_URL=sqlite:///:memory: XCLOSET_JOB_BACKEND=inline \
  XCLOSET_REVIEW_BACKEND=sql XCLOSET_REVIEW_SCENARIO_STYLIST=false \
  XCLOSET_EMBEDDING_PROVIDER=hash python -X utf8 -m pytest -q -rs \
  tests/test_trends.py tests/test_search.py tests/test_sql_trends.py \
  tests/test_closet_search.py tests/test_memory.py \
  tests/test_external_review_sql_flow.py tests/test_unified_data_source.py \
  tests/test_bridge_liuboyuan.py tests/test_local_clip_embedder.py \
  tests/test_embedding_settings.py tests/test_reindex_garments.py \
  tests/test_postgres_data_handoff.py tests/test_pg_garment_vectors.py
```

- 汇总结果为 **159 passed, 2 skipped**。跳过项为外部复核器缺失场景（模块已存在）和需单独设置 `TEST_REINDEX_DATABASE_URL` 的完整 reindex 集成用例。
- PostgreSQL 交接专项 **4/4** 通过，另验证跨连接衣橱向量共享、用户/模型/品类隔离，以及趋势持久化和查询规则。
- 脱敏回归覆盖 `TrendsService` 和 HTTP 推荐 Job 的完整调用路径，确认固定 warning 到达推荐结果、合成异常详情留在服务端日志。PR #15 的候选部分缺失 warning 透传用例同时通过。CLIP 相关用例采用隔离模型测试及配置装配测试。
- 额外复跑历史 `verify_postgres.py` 时，迁移及结构检查通过，随后联合验收在上传步骤失败。当前主线的 `acceptance_unified.py` 使用拼接文件头的旧 JPEG 样例，完整像素解码失败，导致“上传 201”断言失败并提前退出。这一兼容性问题记录为当前验收限制，历史 14/14 仅归属于 `8fd44a8`。
