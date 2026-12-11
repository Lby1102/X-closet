# X Closet 后端镜像（FastAPI + Worker 共用）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先装依赖，代码变更时不必重装（层缓存）
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 图片落在挂载卷上，容器重建不丢
ENV XCLOSET_MEDIA_ROOT=/app/uploads

EXPOSE 8000

# 生产入口用 alembic 迁移；compose 里覆盖成 "alembic upgrade head && uvicorn ..."
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
