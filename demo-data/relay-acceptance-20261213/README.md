# 真实模型验收素材与数据

本目录保存 2026-12-13 本机真实模型验收使用的合成素材，以及对应的推荐、三日规划和试穿结果。人物由图像模型生成，衣物图由验收程序绘制。

## 文件

- `images/` 包含 6 张衣物图、1 张合成人像和1张通过质检的试穿结果，共8张，约4.04 MB。
- `demo-data.json` 包含图片文件路径、SHA-256、像素尺寸、衣物标签、推荐结果、三日计划、试穿结果、画像版本和验收检查结果。
- 图像编辑模型为 `gpt-image-2`，文本及视觉模型为 `gpt-6.2-sol`。
- 本轮10项检查全部通过，8个异步任务成功。天气使用 `hot` 固定响应。

## 使用

1. 按项目 [本机交付指南](../../docs/local-delivery.md) 启动服务。
2. 从衣橱页面上传 `images/` 中的衣物图，按 `demo-data.json` 的标签核对后确认入库。
3. 在推荐页面选择场景，生成并保存搭配。
4. 在试穿页面选择已保存搭配中的上衣，并上传 `images/person.png`。
5. `images/tryon-result.png` 为本次通过人物检测和成图质检后保存的结果。

JSON 中的 `garment_id`、`image_id`、`outfit_id` 和任务相关 ID 属于本次验收记录。在其他数据库上传后会生成新 ID，调用 API 时使用新返回的 ID。JSON 中的图片引用均使用本目录内的相对路径。

## 模型配置

基址、模型名、超时等配置保存在 [中转站配置模板](../../backend/.env.relay.example)。将其复制为 `backend/.env`，把 `YOUR_BOYUAN_RELAY_API_KEY` 替换为获授权的项目 key，然后启动真实模式。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/local.ps1 start --real --clip --weather hot
```

真实 API key 保存在被 Git 忽略的本机配置文件中。
