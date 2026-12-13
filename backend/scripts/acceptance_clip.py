#!/usr/bin/env python3
"""CLIP + pgvector 功能验收脚本

本脚本验证本地 CLIP 语义向量的**技术正确性**：
- ✅ 真实 CLIP 模型编码
- ✅ 向量维度、归一化验证
- ✅ pgvector 扩展写入与检索
- ✅ 相似度排序正确性

**不验证语义质量**：
- ❌ 不评估真实图片的语义理解准确度
- ❌ 不需要用户原始图片
- ❌ 使用合成测试图片即可验证技术链路

环境要求：
    XCLOSET_EMBEDDING_PROVIDER=clip
    XCLOSET_DATABASE_URL=postgresql+psycopg2://...（需有创建数据库权限）
    
运行方式：
    ../../.zcode/clip-venv/Scripts/python.exe scripts/acceptance_clip.py
    
退出码：
    0 - 验收通过
    1 - 验收失败或配置错误
"""

import asyncio
import io
import sys
import tempfile
import uuid
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def create_test_image(color: tuple[int, int, int], size: tuple[int, int] = (64, 64)) -> bytes:
    """创建纯色测试图片（JPEG格式）"""
    from PIL import Image
    
    img = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


async def main() -> int:
    """主验收流程"""
    print("=" * 70)
    print("CLIP + pgvector 功能验收")
    print("=" * 70)
    
    # ---- Phase 1: 配置检查 -------------------------------------------------- #
    print("\n[1/6] 检查配置...")
    
    from app.core.config import Settings
    
    settings = Settings()
    
    # 检查 embedding provider
    if settings.embedding_provider != "clip":
        print("❌ XCLOSET_EMBEDDING_PROVIDER 必须设置为 'clip'", file=sys.stderr)
        print(f"   当前值: {settings.embedding_provider}", file=sys.stderr)
        return 1
    
    # 检查 PostgreSQL
    if settings.uses_sqlite:
        print("❌ 需要 PostgreSQL 数据库（CLIP 依赖 pgvector 扩展）", file=sys.stderr)
        print("   请设置 XCLOSET_DATABASE_URL=postgresql+psycopg2://...", file=sys.stderr)
        return 1
    
    print(f"✅ Embedding provider: {settings.embedding_provider}")
    print(f"✅ Embedding device: {settings.embedding_device}")
    print(f"✅ Database: PostgreSQL")
    
    # ---- Phase 2: 创建临时数据库 -------------------------------------------- #
    print("\n[2/6] 创建临时数据库...")
    
    from sqlalchemy import create_engine, text
    from urllib.parse import urlparse, urlunparse
    
    # 解析原始数据库 URL
    parsed = urlparse(settings.resolved_database_url)
    base_db = parsed.path.lstrip("/") or "postgres"
    
    # 连接到 postgres 数据库创建临时数据库
    admin_url = urlunparse(parsed._replace(path="/postgres"))
    temp_db_name = f"xcloset_clip_test_{uuid.uuid4().hex[:8]}"
    
    try:
        admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        with admin_engine.connect() as conn:
            # 检查是否有创建数据库权限
            result = conn.execute(text("SELECT current_user, current_database()"))
            user, db = result.fetchone()
            print(f"   连接用户: {user}@{db}")
            
            # 创建临时数据库
            conn.execute(text(f'CREATE DATABASE "{temp_db_name}"'))
            print(f"✅ 临时数据库: {temp_db_name}")
        
        admin_engine.dispose()
    except Exception as exc:
        print(f"❌ 创建临时数据库失败: {exc}", file=sys.stderr)
        print("   提示: 需要 PostgreSQL 创建数据库权限", file=sys.stderr)
        return 1
    
    # 构造临时数据库 URL
    temp_db_url = urlunparse(parsed._replace(path=f"/{temp_db_name}"))
    temp_settings = Settings(database_url=temp_db_url)
    
    try:
        # ---- Phase 3: 初始化表和扩展 ---------------------------------------- #
        print("\n[3/6] 初始化数据库结构...")
        
        from app.core.db import Base, Database
        from app.db import models as _  # 确保模型已注册
        
        temp_engine = create_engine(temp_db_url)
        
        # 创建 pgvector 扩展
        with temp_engine.connect() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.commit()
            print("✅ pgvector 扩展已启用")
        
        # 创建所有表
        Base.metadata.create_all(temp_engine)
        
        # 验证表已创建
        with temp_engine.connect() as conn:
            result = conn.execute(text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name IN ('users', 'garments', 'garment_vectors')"
            ))
            tables = {row[0] for row in result}
            if len(tables) != 3:
                print(f"❌ 表创建失败: {tables}", file=sys.stderr)
                return 1
        
        print("✅ 数据库表已创建")
        
        # ---- Phase 4: 编码测试图片 ------------------------------------------ #
        print("\n[4/6] 运行真实 CLIP 编码...")
        
        from app.liuboyuan.embedding_api import LocalClipEmbedder
        
        embedder = LocalClipEmbedder(device=settings.embedding_device)
        print(f"   模型: {embedder.model}")
        print(f"   设备: {embedder.device}")
        print(f"   向量维度: {embedder.dimension}")
        
        # 创建三张不同颜色的测试图片
        test_images = {
            "red": create_test_image((255, 0, 0)),
            "green": create_test_image((0, 255, 0)),
            "blue": create_test_image((0, 0, 255)),
        }
        
        embeddings = {}
        for name, image_bytes in test_images.items():
            print(f"   编码 {name} 图片...")
            vector = await embedder.embed_image(None, image_bytes)
            
            # 验证向量
            if len(vector) != embedder.dimension:
                print(f"❌ 向量维度错误: {len(vector)} != {embedder.dimension}", file=sys.stderr)
                return 1
            
            # 验证归一化
            import math
            norm = math.sqrt(sum(v * v for v in vector))
            if not math.isclose(norm, 1.0, abs_tol=1e-5):
                print(f"❌ 向量未归一化: norm={norm}", file=sys.stderr)
                return 1
            
            embeddings[name] = vector
            print(f"      ✅ 维度={len(vector)}, norm={norm:.6f}")
        
        # ---- Phase 5: pgvector 写入与检索 ----------------------------------- #
        print("\n[5/6] 验证 pgvector 检索...")
        
        from sqlalchemy.orm import Session
        from app.db.models import UserRow, GarmentRow
        from app.integration.pg_vectors import PgGarmentVectorStore
        from app.core.db import Database
        
        with Session(temp_engine) as session:
            # 创建测试用户
            user = UserRow(user_id="u_clip_test", display_name="CLIP Test User")
            session.add(user)
            
            # 创建三个 garment
            for i, (color, image_bytes) in enumerate(test_images.items(), 1):
                garment = GarmentRow(
                    garment_id=f"g_{color}",
                    user_id="u_clip_test",
                    image_id=f"img_{color}",
                    image_url=f"/media/{color}.jpg",
                    tags={"category": "top", "color": color},
                )
                session.add(garment)
            
            session.commit()
            print("   ✅ 创建 3 个 garment")
        
        # 写入向量到 pgvector
        db = Database(temp_db_url)
        vector_store = PgGarmentVectorStore(db, model=embedder.model)
        
        for color, vector in embeddings.items():
            await vector_store.upsert_garment(
                user_id="u_clip_test",
                garment_id=f"g_{color}",
                category="top",
                vector=vector,
                model=embedder.model,
            )
        
        print("   ✅ 写入 3 个向量到 pgvector")
        
        # 检索测试：用 red 查询，应返回 red 最相似
        results = await vector_store.search_garments(
            user_id="u_clip_test",
            category="top",
            vector=embeddings["red"],
            limit=3,
        )
        
        if len(results) != 3:
            print(f"❌ 检索结果数量错误: {len(results)} != 3", file=sys.stderr)
            return 1
        
        # 验证排序：red 应该最相似（similarity最高）
        # search_garments 返回 list[tuple[garment_id, similarity]]
        top_garment_id, top_similarity = results[0]
        if top_garment_id != "g_red":
            print(f"❌ 检索排序错误: 最相似={top_garment_id}, 期望=g_red", file=sys.stderr)
            return 1
        
        print("   ✅ 检索结果排序正确:")
        for i, (garment_id, similarity) in enumerate(results, 1):
            print(f"      {i}. {garment_id} (similarity={similarity:.4f})")
        
        # ---- Phase 6: 验证向量补建接口（不验证完整流程）--------------------- #
        print("\n[6/6] 验证补建接口...")
        
        # 删除一个向量，验证indexed_categories能检测到缺失
        from sqlalchemy import delete
        from app.db.models import GarmentVectorRow
        
        with Session(temp_engine) as session:
            session.execute(
                delete(GarmentVectorRow).where(
                    GarmentVectorRow.user_id == "u_clip_test",
                    GarmentVectorRow.garment_id == "g_blue",
                )
            )
            session.commit()
        
        # 验证indexed_categories检测到缺失
        indexed = await vector_store.indexed_categories("u_clip_test")
        if "g_blue" in indexed:
            print(f"❌ 向量未删除", file=sys.stderr)
            return 1
        
        if len(indexed) != 2:
            print(f"❌ indexed_categories 结果错误: {len(indexed)} != 2", file=sys.stderr)
            return 1
        
        print(f"   ✅ indexed_categories 正确检测缺失向量")
        print(f"   ✅ 已索引: {sorted(indexed.keys())}")
        print(f"   ⚠️  ensure_indexed 完整补建流程需要真实图片文件（已在单元测试中验证）")
        
        # 验证 garment 未被删除
        with Session(temp_engine) as session:
            garment_count = session.query(GarmentRow).filter(
                GarmentRow.user_id == "u_clip_test"
            ).count()
            
            if garment_count != 3:
                print(f"❌ Garment 数据被删除: {garment_count} != 3", file=sys.stderr)
                return 1
        
        print("   ✅ Garment 数据完整")
        
        temp_engine.dispose()
        
    finally:
        # ---- Cleanup: 删除临时数据库 ---------------------------------------- #
        print(f"\n清理临时数据库...")
        
        try:
            admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
            with admin_engine.connect() as conn:
                # 断开所有连接
                conn.execute(text(f"""
                    SELECT pg_terminate_backend(pid)
                    FROM pg_stat_activity
                    WHERE datname = '{temp_db_name}' AND pid <> pg_backend_pid()
                """))
                
                # 删除数据库
                conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db_name}"'))
                print(f"✅ 临时数据库已删除")
            
            admin_engine.dispose()
        except Exception as exc:
            print(f"⚠️  清理失败: {exc}", file=sys.stderr)
            print(f"   请手动删除: DROP DATABASE \"{temp_db_name}\";", file=sys.stderr)
    
    # ---- Summary ------------------------------------------------------------ #
    print("\n" + "=" * 70)
    print("✅ CLIP + pgvector 功能验收通过")
    print("=" * 70)
    print("\n注意事项:")
    print("  • 本验收仅验证技术链路（编码、存储、检索）")
    print("  • 语义质量需人工评估真实图片检索效果")
    print("  • 生产环境请使用 reindex_garments.py 重建用户向量")
    print()
    
    return 0


if __name__ == "__main__":
    try:
        exit_code = asyncio.run(main())
        sys.exit(exit_code)
    except KeyboardInterrupt:
        print("\n验收已中断", file=sys.stderr)
        sys.exit(130)
    except Exception as exc:
        print(f"\n❌ 验收异常: {exc}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)
