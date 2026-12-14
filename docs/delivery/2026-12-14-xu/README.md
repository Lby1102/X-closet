# 宇飞增量材料归档与采用范围

来源：宇飞交付 `XCloset-Xu-20261214.zip`，补丁基线 `bef5c59`，还原候选 Git tree 为 `ab47ad53e5dba6f20b819feab6d44e575ae9c4b9`。这是精选材料归档，不是完整压缩包或最终应用代码。代码取舍与统一展示口径见 [最终展示说明](../../final-presentation-brief-20261214.md)。

## 已采用与未采用

- 已提取天气服务修正及其测试，运行提交为 `6c0b7f64e6616f5a762602c1a6a1232e228b21ce`。天气预报接入原主线已存在，此次贡献是修正未知城市、缺值、日期校验和缓存模式隔离。
- 候选后端在含 CLIP 缓存的环境复测 496 passed、12 skipped、10 subtests；候选前端 build 通过、Playwright 39 passed。这些结果不代表候选版真实模型链路已复验。
- 本轮不合入候选推荐容错、选衣排序、规划重排、离线路由、前端重构和整套试穿公开接口；它们作为独立探索保留在宇飞原始补丁中。测试通过并不能替代视觉否决边界和实时模型验证。
- 整套试穿 A/B 图片为外部预生成素材，本归档未收录其成图和候选前端 WebP，避免与正式上衣试穿的本机真实生成回执混淆。

## 材料入口

- [历史案例与限制](02-evidence/README.md)：宇飞原说明，保留其历史验证范围；其中“CLIP 未消除”的描述为交付时状态，本次完整候选复测已用正确模型环境通过。
- [绿色请求对照](02-evidence/green-comparison.png)：同版本改变当次输入，不是版本改进对照，也不是长期记忆学习证据。
- [商务规则改进](02-evidence/business-comparison.png)：同输入不同规则版本；合计 2/6 → 3/3，同时备选减少。
- [规划改进对照](02-evidence/packing-comparison.png)及[候选规划页面](02-evidence/1280-planning.png)：历史候选结果，不是正式运行版本截图。
- [衣物来源与标签](03-wardrobe/照片来源与标签.md)、[素材清单](03-wardrobe/manifest.json)及 `03-wardrobe/photos/`：15 件实物图，可在独立测试用户中按标签重新入库，不会随拉取代码自动进入数据库。
- [文件校验值](file-checksums.json)：`bytes`/`sha256` 对应仓库中Git对象的内容；`source_size_bytes`/`source_sha256` 对应宇飞原交付文件。文本换行规范化可能使两者不同，图片内容不变。
- [整合评审回执](integration-review.json)：候选与最终运行版本的独立测试结果及未采用原因。
- [最终天气联网回执](final-weather-verification.json)：主助手在冻结运行版本上重新查询的三条预报及未知城市错误，和宇飞历史天气回执分开保存。

## 数字与许可

15 个不同请求场景，三轮共45次提交；每轮14个有解成功、1个刻意无解。天气、人工标签和本地规则固定。不得称为真实模型准确率或用户满意度。

11张衣裤外套来自 Clothing Dataset（Alexey Grigorev及贡献者，CC0）；4张鞋图来自 Amazon Berkeley Objects（© Amazon.com，CC BY 4.0）。截图中的图片也需保留来源、许可和去背景/裁剪/缩放/拼排说明，完整署名见逐件说明及许可全文。不得暗示品牌或数据集作者背书。

正式真实模型合成案例仍以 [2026-12-13 共享验收数据](../../../demo-data/relay-acceptance-20261213/README.md) 为证据；它与本归档是不同实验。
