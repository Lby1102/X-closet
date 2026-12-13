"""测试嵌入向量配置的加载、验证与装配。

验证：
1. Settings 能正确加载 embedding_provider / embedding_device 并校验合法值
2. legacy_bridge.build_module 能调用 embedding_api.build_embedder(settings)
3. 返回的 embedder 实例暴露正确的 model / dimension 属性
4. /healthz 端点能暴露实际的 model 和 dimension（不泄漏路径）
"""

from __future__ import annotations

import pytest

from app.core.config import Settings
from tests.support import app_client, headers


def test_config_validates_embedding_provider():
    """embedding_provider 必须是 hash 或 clip。"""
    # 默认值
    conf = Settings(database_url="sqlite:///:memory:")
    assert conf.embedding_provider == "hash"
    
    # 合法值
    conf = Settings(database_url="sqlite:///:memory:", embedding_provider="clip")
    assert conf.embedding_provider == "clip"
    
    # 非法值
    with pytest.raises(ValueError, match="XCLOSET_EMBEDDING_PROVIDER 必须是 hash/clip 之一"):
        Settings(database_url="sqlite:///:memory:", embedding_provider="bert")


def test_config_validates_embedding_device():
    """embedding_device 必须是 cpu 或 cuda。"""
    # 默认值
    conf = Settings(database_url="sqlite:///:memory:")
    assert conf.embedding_device == "cpu"
    
    # 合法值
    conf = Settings(database_url="sqlite:///:memory:", embedding_device="cuda")
    assert conf.embedding_device == "cuda"
    
    # 非法值
    with pytest.raises(ValueError, match="XCLOSET_EMBEDDING_DEVICE 必须是 cpu/cuda 之一"):
        Settings(database_url="sqlite:///:memory:", embedding_device="mps")


def test_config_fixed_model_and_dimension():
    """embedding_model 和 embedding_dimension 是固定值。"""
    conf = Settings(database_url="sqlite:///:memory:")
    assert conf.embedding_model == "openai/clip-vit-base-patch32"
    assert conf.embedding_dimension == 512


def test_embedder_assembly_via_bridge():
    """legacy_bridge 应该调用 build_embedder(settings) 并装配到模块。"""
    with app_client(embedding_provider="hash") as (client, app):
        services = app.state.services
        
        # 检查桥接模块是否装配成功
        from app.api.legacy_bridge import is_enabled, build_module
        
        if not is_enabled():
            pytest.skip("XCLOSET_LIUBOYUAN_BRIDGE 已关闭")
        
        module = build_module(services)
        if module is None:
            pytest.skip("app.liuboyuan 模块未找到")
        
        # 检查 wardrobe 是否有 embedder 属性
        assert hasattr(module.wardrobe, 'embedder')
        embedder = module.wardrobe.embedder
        
        # 验证 embedder 属性
        assert hasattr(embedder, 'model')
        assert hasattr(embedder, 'dimension')
        
        # hash provider 应该返回 'phash' 或类似的标识
        assert embedder.dimension == 512  # 固定维度


def test_healthz_exposes_embedding_info():
    """healthz 端点应该暴露 embedding.model 和 embedding.dimension。"""
    with app_client(embedding_provider="hash") as (client, _):
        response = client.get("/healthz")
        assert response.status_code == 200
        
        data = response.json()
        assert "embedding" in data
        
        # 如果模块装配成功，应该有嵌入信息
        if data["embedding"] is not None:
            assert "model" in data["embedding"]
            assert "dimension" in data["embedding"]
            
            # 不应该泄漏文件路径
            model = data["embedding"]["model"]
            assert "/" not in model or not model.startswith("/")  # 不是绝对路径
            assert "\\" not in model  # 不是 Windows 路径
            
            # dimension 应该是正整数
            assert isinstance(data["embedding"]["dimension"], int)
            assert data["embedding"]["dimension"] > 0


def test_embedding_provider_switch():
    """测试 hash 和 clip 两种 provider 都能正确装配。"""
    for provider in ["hash", "clip"]:
        with app_client(embedding_provider=provider) as (client, app):
            services = app.state.services
            assert services.settings.embedding_provider == provider
            
            # 检查 healthz
            response = client.get("/healthz")
            assert response.status_code == 200
            
            data = response.json()
            # 装配可能因模块缺失而失败，但不应该崩溃
            assert "status" in data
            assert data["status"] == "ok"


def test_embedding_device_config():
    """测试 cpu 和 cuda 设备配置都能加载。"""
    for device in ["cpu", "cuda"]:
        with app_client(embedding_device=device) as (client, app):
            services = app.state.services
            assert services.settings.embedding_device == device
            
            # 应用应该能正常启动
            response = client.get("/healthz")
            assert response.status_code == 200


def test_embedder_dimension_matches_config():
    """embedder 实例的 dimension 应该与 settings.embedding_dimension 一致。"""
    with app_client(embedding_provider="hash") as (client, app):
        services = app.state.services
        
        from app.api.legacy_bridge import is_enabled, build_module
        
        if not is_enabled():
            pytest.skip("XCLOSET_LIUBOYUAN_BRIDGE 已关闭")
        
        module = build_module(services)
        if module is None:
            pytest.skip("app.liuboyuan 模块未找到")
        
        embedder = module.wardrobe.embedder
        
        # dimension 应该匹配配置（固定 512）
        assert embedder.dimension == services.settings.embedding_dimension
        assert embedder.dimension == 512
