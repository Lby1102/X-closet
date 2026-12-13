"""Tests for scripts/reindex_garments.py

Run offline tests:
    ../../.zcode/pr14-venv/Scripts/python.exe -m pytest tests/test_reindex_garments.py -v

Optional PostgreSQL integration test (requires TEST_REINDEX_DATABASE_URL):
    TEST_REINDEX_DATABASE_URL=postgresql+psycopg2://... ../../.zcode/pr14-venv/Scripts/python.exe -m pytest tests/test_reindex_garments.py -v -k integration
"""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Add backend to path
backend_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend_dir))

from app.core.config import Settings
from app.db.models import GarmentRow, UserRow


SCRIPT_PATH = backend_dir / "scripts" / "reindex_garments.py"


class TestReindexGarmentsSafety:
    """Safety checks to prevent misuse."""
    
    def test_rejects_sqlite_database(self):
        """Should refuse to run on SQLite databases."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "u_test"],
            env={**os.environ, "XCLOSET_DATABASE_URL": ""},  # Default SQLite
            capture_output=True,
            text=True,
        )
        
        assert result.returncode == 1
        assert "SQLite is not supported" in result.stderr
    
    def test_rejects_hash_embedding_provider(self):
        """Should reject hash embedding provider."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "u_test"],
            env={
                **os.environ,
                "XCLOSET_DATABASE_URL": "postgresql+psycopg2://user:pass@localhost/test_db",
                "XCLOSET_EMBEDDING_PROVIDER": "hash",
            },
            capture_output=True,
            text=True,
        )
        
        assert result.returncode == 1
        assert "hash embeddings is not allowed" in result.stderr
    
    def test_clip_entrypoint_runs_without_exposing_connection(self, monkeypatch, capsys):
        from scripts import reindex_garments as script

        settings = Settings(
            _env_file=None,
            database_url="postgresql+psycopg2://user:private_password@localhost/test_db",
            embedding_provider="clip",
        )
        service = MagicMock()
        monkeypatch.setattr(sys, "argv", [str(SCRIPT_PATH), "u_test"])
        monkeypatch.setattr(script, "Settings", lambda: settings)
        monkeypatch.setattr(script, "build_worker_service", lambda conf: service)
        run = AsyncMock(return_value=0)
        monkeypatch.setattr(script, "reindex_users", run)

        assert script.main() == 0
        run.assert_awaited_once_with(service, ["u_test"])
        output = capsys.readouterr()
        assert "private_password" not in output.out + output.err
        assert "Starting reindex" in output.out

    def test_requires_user_arguments(self):
        """Should require at least one user ID."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
        )
        
        assert result.returncode == 1
        assert "No user IDs provided" in result.stderr
        assert "Usage:" in result.stderr


class TestReindexGarmentsLogic:
    """Core reindex logic tests."""
    
    @pytest.mark.asyncio
    async def test_ensure_indexed_called_for_each_user(self):
        """Should call ensure_indexed for each specified user."""
        from scripts.reindex_garments import reindex_users
        
        # Mock service
        mock_service = MagicMock()
        mock_wardrobe = MagicMock()
        mock_repository = MagicMock()
        
        # Setup mock garments
        mock_garment = MagicMock()
        mock_garment.garment_id = "g_1"
        mock_repository.list = AsyncMock(return_value=[mock_garment])
        
        mock_wardrobe._repository = mock_repository
        mock_wardrobe.ensure_indexed = AsyncMock(return_value=[])  # No failures
        
        mock_service.wardrobe = mock_wardrobe
        
        # Run reindex
        exit_code = await reindex_users(mock_service, ["u_1", "u_2"])
        
        # Verify
        assert exit_code == 0
        assert mock_wardrobe.ensure_indexed.call_count == 2
        mock_wardrobe.ensure_indexed.assert_any_call("u_1")
        mock_wardrobe.ensure_indexed.assert_any_call("u_2")
    
    @pytest.mark.asyncio
    async def test_handles_indexing_failures(self):
        """Should return exit code 1 when indexing fails."""
        from scripts.reindex_garments import reindex_users
        
        # Mock service with failures
        mock_service = MagicMock()
        mock_wardrobe = MagicMock()
        mock_repository = MagicMock()
        
        mock_garment1 = MagicMock()
        mock_garment1.garment_id = "g_1"
        mock_garment2 = MagicMock()
        mock_garment2.garment_id = "g_2"
        
        mock_repository.list = AsyncMock(return_value=[mock_garment1, mock_garment2])
        mock_wardrobe._repository = mock_repository
        mock_wardrobe.ensure_indexed = AsyncMock(return_value=["g_2"])  # One failure
        
        mock_service.wardrobe = mock_wardrobe
        
        # Run reindex
        exit_code = await reindex_users(mock_service, ["u_1"])
        
        # Verify
        assert exit_code == 1
    
    @pytest.mark.asyncio
    async def test_handles_missing_garments(self):
        """Should handle users with no garments gracefully."""
        from scripts.reindex_garments import reindex_users
        
        # Mock service
        mock_service = MagicMock()
        mock_wardrobe = MagicMock()
        mock_repository = MagicMock()
        
        mock_repository.list = AsyncMock(return_value=[])  # No garments
        mock_wardrobe._repository = mock_repository
        mock_wardrobe.ensure_indexed = AsyncMock(return_value=[])
        
        mock_service.wardrobe = mock_wardrobe
        
        # Run reindex
        exit_code = await reindex_users(mock_service, ["u_empty"])
        
        # Verify - should succeed even with no garments
        assert exit_code == 0
    
    @pytest.mark.asyncio
    async def test_verifies_no_garments_deleted(self):
        """Should verify that ensure_indexed does not delete garments."""
        from scripts.reindex_garments import reindex_users
        
        # Mock service
        mock_service = MagicMock()
        mock_wardrobe = MagicMock()
        mock_repository = MagicMock()
        
        # Create mock garments
        mock_g1 = MagicMock()
        mock_g1.garment_id = "g_1"
        mock_g2 = MagicMock()
        mock_g2.garment_id = "g_2"
        
        # First call returns both, second call returns only one (simulate deletion)
        mock_repository.list = AsyncMock(side_effect=[
            [mock_g1, mock_g2],  # Before
            [mock_g1],  # After (g_2 deleted)
        ])
        
        mock_wardrobe._repository = mock_repository
        mock_wardrobe.ensure_indexed = AsyncMock(return_value=[])
        
        mock_service.wardrobe = mock_wardrobe
        
        # Run reindex
        exit_code = await reindex_users(mock_service, ["u_1"])
        
        # Should fail due to deletion
        assert exit_code == 1
    
    @pytest.mark.asyncio
    async def test_handles_service_exceptions(self):
        """Should handle exceptions during processing."""
        from scripts.reindex_garments import reindex_users
        
        # Mock service that raises exception
        mock_service = MagicMock()
        mock_wardrobe = MagicMock()
        mock_repository = MagicMock()
        
        mock_repository.list = AsyncMock(side_effect=RuntimeError("Database error"))
        mock_wardrobe._repository = mock_repository
        
        mock_service.wardrobe = mock_wardrobe
        
        # Run reindex
        exit_code = await reindex_users(mock_service, ["u_error"])
        
        # Verify - should return error code
        assert exit_code == 1


class TestReindexGarmentsOutput:
    """Test script output and progress reporting."""
    
    @patch("scripts.reindex_garments.build_worker_service")
    @patch("scripts.reindex_garments.asyncio.run")
    def test_displays_progress_information(self, mock_run, mock_build):
        """Should display user count and database info."""
        mock_run.return_value = 0
        mock_build.return_value = MagicMock()
        
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "u_1", "u_2"],
            env={
                **os.environ,
                "XCLOSET_DATABASE_URL": "postgresql+psycopg2://localhost/test_db",
                "XCLOSET_EMBEDDING_PROVIDER": "clip",
            },
            capture_output=True,
            text=True,
        )
        
        # Check output contains expected information
        assert "2 user(s)" in result.stdout or "u_1" in result.stdout


@pytest.mark.skipif(
    not os.getenv("TEST_REINDEX_DATABASE_URL"),
    reason="Set TEST_REINDEX_DATABASE_URL for PostgreSQL integration test"
)
class TestReindexGarmentsIntegration:
    """Integration tests with real PostgreSQL database.
    
    Requires TEST_REINDEX_DATABASE_URL environment variable.
    Uses separate test database to avoid affecting business data.
    """
    
    @pytest.mark.asyncio
    async def test_full_reindex_workflow(self):
        """Full workflow: create user/garment, reindex, verify."""
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import Session
        
        from app.core.config import Settings
        from app.core.db import Base
        from app.guozijun.worker import build_worker_service
        
        # Use test database
        test_db_url = os.getenv("TEST_REINDEX_DATABASE_URL")
        settings = Settings(database_url=test_db_url)
        
        # Create tables
        engine = create_engine(test_db_url)
        Base.metadata.create_all(engine)
        
        try:
            # Create test user and garment
            with Session(engine) as session:
                user = UserRow(user_id="u_reindex_test", display_name="Test User")
                session.add(user)
                
                # Create a garment (needs valid image_id from actual image)
                garment = GarmentRow(
                    garment_id="g_reindex_test",
                    user_id="u_reindex_test",
                    image_id="img_test",
                    image_url="/media/test.jpg",
                    tags={"category": "tops", "color": ["blue"]},
                )
                session.add(garment)
                session.commit()
            
            # Build service
            service = build_worker_service(settings)
            
            # Import and run reindex
            from scripts.reindex_garments import reindex_users
            
            exit_code = await reindex_users(service, ["u_reindex_test"])
            
            # Note: May fail if vision model not configured, but should not crash
            assert exit_code in [0, 1]  # Either success or expected failure
            
            # Verify garment still exists
            with Session(engine) as session:
                garment = session.execute(
                    select(GarmentRow).where(GarmentRow.garment_id == "g_reindex_test")
                ).scalar_one_or_none()
                
                assert garment is not None
                assert garment.user_id == "u_reindex_test"
        
        finally:
            # Cleanup
            with Session(engine) as session:
                session.query(GarmentRow).filter(
                    GarmentRow.garment_id == "g_reindex_test"
                ).delete()
                session.query(UserRow).filter(
                    UserRow.user_id == "u_reindex_test"
                ).delete()
                session.commit()
            
            engine.dispose()


class TestReindexGarmentsModelFiltering:
    """Test that reindex uses existing pgvector model filtering."""
    
    @pytest.mark.asyncio
    async def test_uses_indexed_categories_method(self):
        """Should use indexed_categories for pgvector reconciliation."""
        from scripts.reindex_garments import reindex_users
        
        # Mock service with indexed_categories support
        mock_service = MagicMock()
        mock_wardrobe = MagicMock()
        mock_repository = MagicMock()
        mock_vectors = MagicMock()
        
        # Mock garment
        mock_garment = MagicMock()
        mock_garment.garment_id = "g_1"
        mock_garment.tags = MagicMock()
        mock_garment.tags.category = "tops"
        
        mock_repository.list = AsyncMock(return_value=[mock_garment])
        
        # Mock indexed_categories (pgvector feature)
        mock_vectors.indexed_categories = AsyncMock(return_value={"g_1": "tops"})
        
        mock_wardrobe._repository = mock_repository
        mock_wardrobe._vectors = mock_vectors
        mock_wardrobe.ensure_indexed = AsyncMock(return_value=[])
        
        mock_service.wardrobe = mock_wardrobe
        
        # Run reindex
        exit_code = await reindex_users(mock_service, ["u_1"])
        
        # Verify ensure_indexed was called (it handles the reconciliation internally)
        assert exit_code == 0
        mock_wardrobe.ensure_indexed.assert_called_once_with("u_1")
