# 图片上传、存储与媒体访问交付（2026-12-12）

本轮先交上传切片。复核沿用唐的 PostgreSQL 回执，不把上传自测写成复核重验或上线。基线：main@8fd44a866be1acae78b0e6f91e304df4aff5d0ea；分支：feat/xuyufei-image-upload-20261212。此前郭子骏实现的上传接口、ImageService、LocalDiskStorage 与共享数据归属保留；本次徐宇飞承接解码校验、写盘失败收尾、配置及验收。

## 本次修改及验证

- JPEG/PNG 先检查格式，再验证文件结构和完整像素解码；损坏、伪造、非支持格式、空文件返回 422 / INVALID_IMAGE。
- 单文件上限沿用 10,485,760 字节（10 MiB，协议称 10 MB），边界允许；超限 413 / IMAGE_TOO_LARGE。即使没有 size，应用也最多读取上限加 1 字节。HTTP multipart 解析仍在读取前执行，公网代理还需设置请求体上限。
- XCLOSET_MAX_IMAGE_PIXELS=50000000：按多帧总像素数限制解码资源；超限 422 / INVALID_IMAGE，不静默压缩或改写原图。
- 文件完整写入后原子替换目标；文件保存失败、SQL 提交失败、URL 生成失败有清理测试。未处理的 500 响应同时保留正文及响应头 request_id。
- 共享测试图片已换成合法 JPEG/PNG；相关测试为 **99 passed，6 subtests passed**。命令：python -m pytest tests/test_upload.py tests/test_bridge_liuboyuan.py tests/test_vision_api.py tests/test_contract_api.py tests/test_job_framework.py -q --tb=short。不是全量后端测试，也不是 PostgreSQL 复核重跑。
- 真正运行的本机统一 API + 独立 polling Worker + SQLite + 本地磁盘完成上传/媒体回读。独立读图进程 PID 9284，图片字节 SHA256 与上传原件、API 回读和前端代理回读相同。
- 使用 **768×768 合成衣物插图**，不是实拍/真实识别效果验收。浏览器无接口拦截，真实走统一后端；识别为 HeuristicVisionAnalyzer，前端显式 VITE_VISION_MODE=mock，页面提示未接视觉模型。

## 可直接调用的上传接口

POST /api/v1/images；multipart/form-data 字段 file；请求头 X-User-Id 为预置用户。浏览器不手写 multipart 的 Content-Type/boundary。成功返回 201，正文含 data 和 request_id，响应头也有 X-Request-Id。

在仓库根目录执行（本机服务地址）：

~~~powershell
curl.exe -sS -H "X-User-Id: u_demo" -F "file=@docs/delivery/2026-12-12-images/evidence/sample.png;type=image/png" http://127.0.0.1:8012/api/v1/images
~~~

本轮真实成功响应：

~~~json
{
  "data": {
    "image_id": "img_a28a71d81821",
    "image_url": "/media/u_demo/img_a28a71d81821.png",
    "media_type": "image/png",
    "size_bytes": 7446
  },
  "request_id": "req_16427f19f1254cff"
}
~~~

本轮伪造 PNG 请求：同一接口和用户，file=fake.png、Content-Type=image/png，内容为 PNG 签名后加 fake-content（20 字节）；实际响应：

~~~json
{
  "error": {
    "code": "INVALID_IMAGE",
    "message": "图片无法完整解码：文件已损坏或内容不完整，请重新选择 JPEG/PNG",
    "retryable": false
  },
  "request_id": "req_fd1aa21562a94f1c"
}
~~~

完整请求（方法、路径、请求头、multipart 文件名/MIME/长度/哈希）、响应及 request_id 见 [receipt.json](evidence/receipt.json)。下面的请求都已真实执行：

| 场景 | HTTP | 结果/错误码 | request_id |
| --- | --- | --- | --- |
| png_success | 201 | 成功 | req_16427f19f1254cff |
| jpeg_success | 201 | 成功 | req_2300e7b742d04c99 |
| png_media | 200 | 成功 | req_f894ea8f42434c24 |
| forged_png | 422 | INVALID_IMAGE | req_fd1aa21562a94f1c |
| truncated_jpeg | 422 | INVALID_IMAGE | req_7ba8289dc5c344e9 |
| wrong_format | 422 | INVALID_IMAGE | req_76790ca28fef44c5 |
| empty | 422 | INVALID_IMAGE | req_398e23e9a92940a8 |
| too_large | 413 | IMAGE_TOO_LARGE | req_57dc7dc80f1d430e |
| missing_user | 401 | UNAUTHORIZED | req_db487794453d4e64 |
| cross_user_business_denied | 404 | IMAGE_NOT_FOUND | req_c7933d9be9ee4bdd |
| frontend_media_proxy | 200 | 成功 | req_44b107ab35a1472e |

请求体超限、图片错误都不进入衣橱；本轮先传图片后分析，未确认前 GET /garments 不返回该图对应的单品。上传成功只新增 images 映射和文件。

## 存储和访问的实际位置

| 项目 | 本轮实际配置/结果 |
| --- | --- |
| 实现 | LocalDiskStorage；没有 S3、OSS 或 MinIO 网络存储 |
| 元数据 | SQLite：backend/runtime/upload-acceptance/upload.db；images 保存 image_id、user_id、storage_key、image_url、media_type、size_bytes |
| 媒体根目录 | C:/Users/xu/.codex/worktrees/xuyufei-images-20261212/X-closet/backend/runtime/upload-acceptance/media |
| 主图 storage_key | u_demo/img_a28a71d81821.png |
| 实际文件 | 上述根目录下 u_demo/img_a28a71d81821.png，7446 字节 |
| API 地址 | http://127.0.0.1:8012 |
| API 媒体 URL | http://127.0.0.1:8012/media/u_demo/img_a28a71d81821.png |
| 前端同源代理 URL | http://127.0.0.1:5176/media/u_demo/img_a28a71d81821.png |
| SHA256 | 537880d4100e1753a8cc692be19f3338fa6099549cf8dd499148719f48cf5d4d |
| 浏览器显示 | 768×768，完整解码；见 media-browser.png |
| 可达范围 | 本机 loopback；唐在另一台机器不能使用这里的 localhost |

后端消费者通过 await services.images.content(user_id, image_id) 读取已鉴权的图片字节，或 get(user_id, image_id) 取元数据；他人 image_id 的业务请求返回 404 / IMAGE_NOT_FOUND。API 与 Worker 要使用同一数据库、同一媒体根目录/共享卷。

**媒体安全边界：** /media 目前是公开 StaticFiles 地址，知道 URL 就能读，不能把用户子目录称为媒体鉴权。业务 API 的 user_id 隔离已验证，但私人照片的鉴权媒体路由/限时签名 URL 尚未实现。本轮只有合成图片，未上传个人照片。

## 前端本轮实际范围

现有入库页面已在新统一后端上验证：选择图片 → 上传 → 查询独立 Worker 的分析 Job → 手动改标签 → 确认 → 刷新回查。确认前无衣物记录；确认后并刷新仍为 garment_id=gar_c5e41f69c770，image_id=img_4f1805112053，颜色为“验收蓝”。跨用户业务拒绝由 HTTP 验收覆盖。

截图：[媒体显示](evidence/media-browser.png)、[待确认](evidence/upload-ready.png)、[确认后刷新](evidence/upload-confirmed.png)、[失败提示](evidence/upload-error.png)。[浏览器回执](evidence/browser-receipt.json) 保留真实请求和响应；失败页面显示 INVALID_IMAGE / req_dacf32945f3d4729；console_errors 为空。

没有在本轮新开发/验收推荐、反馈、规划或试穿页面，不把入库截图写成全链路前端已完成。

## 可复跑配置

backend/.env.example 已补说明。API 与独立 Worker 必须都读取下列同一份配置（将根目录换成自己的绝对路径；只在隔离测试库上复跑）：

~~~dotenv
XCLOSET_DATABASE_URL=sqlite:///C:/your-workspace/X-closet/backend/runtime/upload-demo.db
XCLOSET_MEDIA_ROOT=C:/your-workspace/X-closet/backend/runtime/upload-demo-media
XCLOSET_MEDIA_URL_PREFIX=/media
XCLOSET_MAX_IMAGE_BYTES=10485760
XCLOSET_MAX_IMAGE_PIXELS=50000000
XCLOSET_PRESET_USERS=u_demo,u_upload_other
XCLOSET_JOB_BACKEND=polling
XCLOSET_WEATHER_FIXTURES=hot
XCLOSET_REVIEW_BACKEND=external
XCLOSET_VISION_API_KEY=
XCLOSET_VISION_BASE_URL=
XCLOSET_VISION_MODEL=
~~~

安装：在已配置的 Python 环境（本轮 3.13）中 python -m pip install -r backend/requirements-dev.txt。backend 下分别运行 uvicorn app.main:app --host 127.0.0.1 --port 8012 和 python -m app.guozijun.worker --loop。

前端在 frontend 下 npm ci，然后设置 X_CLOSET_API_TARGET=http://127.0.0.1:8012、VITE_DEMO_USER_ID=u_demo、VITE_VISION_MODE=mock 后 npm run dev -- --host 127.0.0.1 --port 5176 --strictPort。/api 和 /media 必须同时代理到该 API；真实识别配齐并验证后再将模式改为 backend。

backend 下执行：

~~~powershell
python scripts/verify_image_upload.py --base-url http://127.0.0.1:8012 --frontend-url http://127.0.0.1:5176 --out runtime/upload-demo-receipt --worker-probe
~~~

--out 需为新的证据目录，脚本拒绝覆盖旧回执。脚本生成合成 JPEG/PNG、真实上传及失败请求、轮询独立 Worker，验证图片哈希。--worker-probe 在另一个进程按同一配置读取图片；脚本不会复制 API 配置，调用方必须提前设置相同 XCLOSET_* 配置。可省略 --frontend-url 跳过代理检查。

统一 Compose 已让 API/Worker 共享 media:/app/uploads 和同一数据库，镜像须重建以装入 Pillow；这次没有启动/部署 Compose，也没有新增公共数据库迁移。Compose 中 review 仍显式 sql，集成时在 API/Worker 两处共同显式 external；不要因本机 healthz 为 ExternalReview 就宣布其他服务启用。

## 复核主线状态和准确调用

#10 已合入 main@8fd44a8；backend/xuyufei-review/review/checker.py 的原始 check 是四参数 async 函数，接收 dict 或 Pydantic 模型，返回 ReviewResult，序列化用 result.model_dump(mode="json")；内部调用不加 HTTP data 包装、不加衣橱第五参。SQL 衣橱通过同一 services.wardrobe.list(user_id) 适配。

**统一后端调用要点：** services.review 是 ExternalReview 适配器时，draft 请先转 RecommendationDraft。该适配器目前按对象的 .outfits 取草案，直接传 dict 会被当作空草案并放行；这是现有适配器边界问题，已列入缺陷表。推荐处理器本来就传 RecommendationDraft，本次不改复核代码、不重做 PG 回执。

~~~python
from app.shared.models import RecommendationDraft

# services 来自 app.guozijun.bootstrap.build_services，API/Worker 配置 external。
# 以下 ID 是附件固定输入的示例，需要当前 user_id 下真实存在已确认衣物。
draft = RecommendationDraft.model_validate({
    "outfits": [{"garment_ids": ["g_fx_top", "g_fx_bottom", "g_fx_shoes"], "reason": "接口样例"}]
})
weather = {"apparent_temp_c": 26, "rain_probability": 0, "wind_kph": 5}
profile = {"explicit": {"liked_styles": [], "avoid_tags": ["plaid"]}}
result = await services.review.check("u_fx_review", draft, weather, profile)
response = result.model_dump(mode="json")
~~~

附件 A（本人已确认 top/bottom/shoes）期望 passed=true；B（换为 g_fx_missing）期望 passed=false 并带该 garment_id/reason；这些是契约输入与期望，**不是本轮重新执行的响应**。保留唐在统一候选 244b604 的真实 PostgreSQL 回执：直接通过 succeeded/复核1次/推荐与搭配各+1；修订通过 succeeded/复核2次/各+1；两次失败 failed/NO_VALID_OUTFIT/复核2次/均+0，成功 GET ID 与 Job 一致。提供方报告复核13 passed、后端349 passed/7 skipped；本轮没有重跑，原始材料继续原地归档。

## 仍缺的配置及下一棒

1. **共享联调访问（唐牵头，刘提供共享数据环境）**：同一 PostgreSQL 连接、共享媒体卷实际挂载和可访问的 API/媒体域名或内网地址。当前本机 URL 不能作为团队或外部模型可达证明。
2. **对象存储（徐实现、刘确认公共映射）**：尚无对象存储实现。需选定 S3/OSS/MinIO 服务、endpoint、bucket、region、后端凭据注入方式、公开基址或签名 URL 策略及网络可达性；现有配置里没有可填后立即启用的 S3 开关，需实现 Storage 适配器并联测。不要把密钥贴群聊或提交代码。
3. **真实服装识别（刘）**：XCLOSET_VISION_API_KEY、XCLOSET_VISION_BASE_URL、XCLOSET_VISION_MODEL（可调 TIMEOUT）及网关连通性；当前留空使用离线启发式。图片上传本身不需要模型密钥。
4. **真实推荐与 Worker（唐）**：接此上传包，用自己的实际参考图生成 image_id，再跑统一环境推荐；请回传基线提交、可达媒体地址、Job/request_id 和 GET 回查结果。本轮不重复催原三条复核验收。
5. **后续徐继续**：前端推荐/反馈/规划/试穿入口及失败提示；试穿 handler 当前仍 mock，真实试穿与质检服务的 URL、模型/凭据和协议待确认；各分支及全组最终验收仍待完成。

交付包准备好不等于已发给唐或刘；本轮未代发消息、未合并、未上线。
