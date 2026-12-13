# 本地 CLIP 图像向量

默认 `hash` 是 SHA256 确定性测试替身，不是感知哈希，不具备语义检索能力。
显式配置 `clip` 后使用本地 `openai/clip-vit-base-patch32`，固定权重版本
`3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268`，输出归一化的 512 维向量。
模型加载或推理失败会报错，不会退回 hash。现有检索层可能返回降级 warning，验收时必须检查。

## 安装和配置

在 backend 目录的独立 Python 环境中运行：

```bash
python -m pip install -r requirements.txt -r requirements-embedding.txt
```

API 和独立 Worker 均设置：

```dotenv
XCLOSET_EMBEDDING_PROVIDER=clip
XCLOSET_EMBEDDING_DEVICE=cpu
```

模型和维度固定，沿用现有 `Vector(512)`，不修改数据库迁移。
首次使用需要从 Hugging Face 下载公开模型（权重约 600 MB）；衣物图片在本机处理，不发送给模型网站。
GPU 可选，需按 PyTorch 官方安装指南选择适合机器的 CUDA 版本。
`/healthz` 的 `embedding.model`、`embedding.dimension` 可用于比对装配配置，但健康检查本身不执行推理。

## 索引切换

先备份目标库，停止旧 hash 配置的写入进程，统一 API/Worker 配置，然后按用户显式补建：

```bash
python scripts/reindex_garments.py u_demo
```

脚本只允许 PostgreSQL 和 clip 配置，不预删向量，复用 `ensure_indexed()`。
存储按模型标识过滤，成功补建时逐条替换旧模型记录，失败项返回非零状态。
请检查每个用户的成功数量并修复失败项，不把部分补建当成全部完成。
不要在同一数据库并行运行不同模型配置的写入进程。
数据库 URL 通过本地环境配置，不在群聊、日志或命令回执中公开凭据。

## 验收

离线专项：

```bash
python -m pytest -q tests/test_local_clip_embedder.py tests/test_embedding_settings.py tests/test_reindex_garments.py
```

真实模型和 PostgreSQL 技术链路：

```bash
python scripts/acceptance_clip.py
```

显式设置 `XCLOSET_EMBEDDING_PROVIDER=clip` 和测试 PostgreSQL 连接。验收脚本要求建库权限，创建随机临时数据库并在结束时清理；不要使用生产管理员连接。
该脚本使用合成图片，验证真实模型编码、512 维归一化、pgvector 写入/召回和模型隔离，不证明真实服装的语义质量，也不证明跨机器访问。

## 本轮结果

- 全量后端回归：385 passed、8 skipped、6 subtests passed。
- 跳过项主要为需显式测试数据库的集成测试；不计为通过。
- 独立真实 CLIP + pgvector 技术验收通过，包括 512 维、归一化、自相似召回和缺失索引检测。
- 真实照片语义质量、跨机器部署、真实试穿/质检不在本轮验收范围。

参考：[模型卡](https://huggingface.co/openai/clip-vit-base-patch32)、[PyTorch 安装](https://pytorch.org/get-started/locally/)。
