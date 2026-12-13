# 本地 CLIP 语义向量配置指南

## 功能说明

X Closet 支持两种图像检索方式：

| 模式 | 技术 | 优势 | 适用场景 |
|------|------|------|----------|
| **hash** (默认) | 感知哈希 (pHash) | 离线、快速、无额外依赖 | 本地开发、演示、CI |
| **clip** | CLIP 语义向量 | 语义理解、更准确 | 生产环境、功能验收 |

## 安装步骤

### 1. 安装依赖

```bash
cd backend
../../.zcode/clip-venv/Scripts/pip.exe install -r requirements-embedding.txt
```

**依赖说明**：
- `torch`：PyTorch 深度学习框架（约 3GB）
- `transformers`：Hugging Face 模型库

**GPU 加速（可选）**：
```bash
# 如有 NVIDIA GPU 和 CUDA 11.8+
../../.zcode/clip-venv/Scripts/pip.exe install torch --index-url https://download.pytorch.org/whl/cu118
```

### 2. 配置环境变量

```bash
# 启用 CLIP 向量
export XCLOSET_EMBEDDING_PROVIDER=clip

# 可选：指定设备（默认 cpu）
export XCLOSET_EMBEDDING_DEVICE=cpu    # 或 cuda

# PostgreSQL 必需（CLIP 需要 pgvector 扩展）
export XCLOSET_DATABASE_URL=postgresql+psycopg2://user:pass@localhost/xcloset
```

### 3. 初始化数据库

```bash
# 创建 pgvector 扩展
psql -d xcloset -c "CREATE EXTENSION IF NOT EXISTS vector;"

# 运行迁移
alembic upgrade head
```

### 4. 验证安装

```bash
# 运行单元测试（隔离模型，快速）
../../.zcode/clip-venv/Scripts/python.exe -m pytest tests/test_local_clip_embedder.py -v

# 运行集成验收（需要临时数据库）
../../.zcode/clip-venv/Scripts/python.exe scripts/acceptance_clip.py
```

## 模型文件

### 自动下载

首次运行时，模型文件自动下载到：
- **Windows**: `C:\Users\<用户>\.cache\huggingface\hub\`
- **Linux/Mac**: `~/.cache/huggingface/hub/`

### 模型信息

- **模型**: `openai/clip-vit-base-patch32`
- **版本**: 固定 revision `3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268`
- **大小**: 约 600MB
- **向量维度**: 512

### 离线使用

模型下载后可离线使用。如需预下载：

```bash
../../.zcode/clip-venv/Scripts/python.exe -c "
from transformers import CLIPModel, CLIPImageProcessor
model = 'openai/clip-vit-base-patch32'
rev = '3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268'
CLIPImageProcessor.from_pretrained(model, revision=rev)
CLIPModel.from_pretrained(model, revision=rev)
print('模型已缓存')
"
```

## 重建向量索引

当切换 embedding 模式时（hash ↔ clip），需要重建向量索引。

### 使用 reindex 脚本

```bash
# 语法
../../.zcode/clip-venv/Scripts/python.exe scripts/reindex_garments.py user_1 user_2 ...

# 示例：为所有预置用户重建
../../.zcode/clip-venv/Scripts/python.exe scripts/reindex_garments.py u_1 u_demo

# 安全检查：
# - 拒绝 SQLite（仅支持 PostgreSQL）
# - 拒绝 hash 模式（需设置 XCLOSET_EMBEDDING_PROVIDER=clip）
# - 只补建缺失向量，不删除现有数据
# - 重建后验证 garment 数量不变
```

### 验证索引

```bash
# 检查向量计数
psql -d xcloset -c "
SELECT user_id, COUNT(*) as vector_count
FROM garment_vectors
GROUP BY user_id;
"

# 应与 garments 表匹配
psql -d xcloset -c "
SELECT user_id, COUNT(*) as garment_count
FROM garments
GROUP BY user_id;
"
```

## 功能验收

### 运行验收脚本

```bash
../../.zcode/clip-venv/Scripts/python.exe scripts/acceptance_clip.py
```

验收内容：
1. ✅ 创建独立临时 PostgreSQL 数据库（不影响 xcloset_local_check）
2. ✅ 运行真实 CLIP 编码（使用缓存模型）
3. ✅ 写入 pgvector 并执行相似度检索
4. ✅ 验证向量维度、归一化、检索结果
5. ✅ 自动清理临时数据库

**注意事项**：
- 验收脚本验证**技术正确性**（维度、归一化、检索可用性）
- **不验证语义质量**（需人工评估真实图片检索效果）
- 不需要用户原始图片（使用合成测试图片）

### 手动测试

```bash
# 1. 上传图片
curl -X POST http://localhost:8000/api/v1/garments \
  -H "X-User-Id: u_1" \
  -F "file=@test.jpg" \
  -F 'tags={"category":"tops","color":["blue"]}'

# 2. 以图搜图
curl -X POST http://localhost:8000/api/v1/garments/search \
  -H "X-User-Id: u_1" \
  -F "image=@query.jpg" \
  -F 'filters={"category":"tops"}'

# 3. 检查向量
psql -d xcloset -c "
SELECT garment_id, embedding_model, vector <=> '[0.1, 0.2, ...]'::vector AS distance
FROM garment_vectors
WHERE user_id = 'u_1'
ORDER BY distance
LIMIT 5;
"
```

## 性能调优

### CPU 推理

```bash
# 单张图片约 1-3 秒（首次加载模型需额外 5-10 秒）
export XCLOSET_EMBEDDING_DEVICE=cpu
```

### GPU 推理

```bash
# 单张图片约 0.1-0.5 秒
export XCLOSET_EMBEDDING_DEVICE=cuda

# 需要：
# - NVIDIA GPU (CUDA Compute Capability 3.5+)
# - CUDA 11.8+ / cuDNN
# - torch CUDA 版本
```

### 批量处理

对于大量图片，使用 reindex 脚本而非 API 逐张上传：

```bash
# Worker 配置
export XCLOSET_JOB_TIMEOUT_SECONDS=600  # 增加超时

# 批量重建
../../.zcode/clip-venv/Scripts/python.exe scripts/reindex_garments.py u_1 u_2 ...
```

## 故障排查

### 问题：ImportError: No module named 'torch'

**原因**：未安装 embedding 依赖

**解决**：
```bash
../../.zcode/clip-venv/Scripts/pip.exe install -r requirements-embedding.txt
```

### 问题：本地图像 Embedding 不可用

**可能原因**：
1. 模型未下载（首次运行需联网）
2. 图片格式损坏
3. 内存不足

**排查**：
```bash
# 检查模型缓存
ls ~/.cache/huggingface/hub/ | grep clip-vit-base-patch32

# 测试单张图片
../../.zcode/clip-venv/Scripts/python.exe -c "
from app.liuboyuan.embedding_api import LocalClipEmbedder
import asyncio
embedder = LocalClipEmbedder()
# 1x1 PNG
png = bytes.fromhex('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000a49444154789c6300010000050001e9a08c980000000049454e44ae426082')
result = asyncio.run(embedder.embed_image(None, png))
print(f'向量维度: {len(result)}')
"
```

### 问题：pgvector 扩展不存在

**错误信息**：`type "vector" does not exist`

**解决**：
```bash
psql -d xcloset -c "CREATE EXTENSION vector;"
```

### 问题：reindex 失败

**常见原因**：
1. 使用 hash 模式（需设置 `XCLOSET_EMBEDDING_PROVIDER=clip`）
2. 使用 SQLite（需切换到 PostgreSQL）
3. 模型加载失败

**排查**：
```bash
# 检查配置
../../.zcode/clip-venv/Scripts/python.exe -c "
from app.core.config import Settings
s = Settings()
print(f'Database: {s.resolved_database_url}')
print(f'Embedding: {s.embedding_provider}')
print(f'Device: {s.embedding_device}')
"
```

## 参考资源

- [CLIP 论文](https://arxiv.org/abs/2103.00020)
- [Hugging Face 模型卡](https://huggingface.co/openai/clip-vit-base-patch32)
- [pgvector 文档](https://github.com/pgvector/pgvector)
- [PyTorch 安装指南](https://pytorch.org/get-started/locally/)
