#!/usr/bin/env python3
"""Reindex garment vectors for specified users.

Usage:
    python scripts/reindex_garments.py user_1 user_2 ...

Requirements:
    - PostgreSQL database (SQLite not supported for safety)
    - Valid user IDs in the database
    - Vision model configured for embedding generation

Exit codes:
    0 - All garments indexed successfully
    1 - Some garments failed to index or configuration error
"""

import asyncio
import sys
from pathlib import Path

# Add backend to path for imports
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import Settings
from app.guozijun.worker import build_worker_service


def main() -> int:
    """Main entry point for reindex script."""
    if len(sys.argv) < 2:
        print("Error: No user IDs provided", file=sys.stderr)
        print(f"Usage: {sys.argv[0]} user_1 user_2 ...", file=sys.stderr)
        return 1

    user_ids = sys.argv[1:]
    
    # Load settings
    settings = Settings()
    
    # Safety check: prevent running on SQLite
    if settings.uses_sqlite:
        print("Error: Reindexing on SQLite is not supported.", file=sys.stderr)
        print("This script is designed for PostgreSQL production environments.", file=sys.stderr)
        print(f"Current database: {settings.resolved_database_url}", file=sys.stderr)
        return 1
    
    # Safety check: reject hash-based embeddings
    if settings.embedding_provider == "hash":
        print("Error: Reindexing with hash embeddings is not allowed.", file=sys.stderr)
        print("Set XCLOSET_EMBEDDING_PROVIDER=clip to use semantic embeddings.", file=sys.stderr)
        print(f"Current provider: {settings.embedding_provider}", file=sys.stderr)
        return 1
    
    print(f"Starting reindex for {len(user_ids)} user(s)...")
    print("Database: PostgreSQL (connection details omitted)")
    
    # Build service container
    try:
        service = build_worker_service(settings)
    except Exception as exc:
        print(f"Error: Failed to initialize services: {exc}", file=sys.stderr)
        return 1
    
    # Run reindex
    return asyncio.run(reindex_users(service, user_ids))


async def reindex_users(service, user_ids: list[str]) -> int:
    """Reindex garments for specified users.
    
    Args:
        service: Service container with wardrobe service
        user_ids: List of user IDs to reindex
    
    Returns:
        0 if all successful, 1 if any failures
    """
    total_failed = 0
    total_indexed = 0
    
    for user_id in user_ids:
        print(f"\nProcessing user: {user_id}")
        
        try:
            # Get wardrobe service
            wardrobe = service.wardrobe
            
            # Count existing garments
            garments = await wardrobe._repository.list(user_id)
            garment_ids_before = {g.garment_id for g in garments}
            garment_count = len(garment_ids_before)
            print(f"  Found {garment_count} garment(s) in database")
            
            if garment_count == 0:
                print(f"  Warning: No garments found for user {user_id}")
                continue
            
            # Reindex using ensure_indexed (补建missing，不删除existing)
            failed_ids = await wardrobe.ensure_indexed(user_id)
            
            # Verify no garments were deleted
            garments_after = await wardrobe._repository.list(user_id)
            garment_ids_after = {g.garment_id for g in garments_after}
            
            if garment_ids_after != garment_ids_before:
                deleted = garment_ids_before - garment_ids_after
                print(f"  ERROR: Garments were deleted: {deleted}", file=sys.stderr)
                total_failed += len(deleted)
            
            success_count = garment_count - len(failed_ids)
            total_indexed += success_count
            total_failed += len(failed_ids)
            
            print(f"  Indexed: {success_count}/{garment_count}")
            
            if failed_ids:
                print(f"  Failed garment IDs: {', '.join(failed_ids)}")
        
        except Exception as exc:
            print(f"  Error processing user {user_id}: {exc}", file=sys.stderr)
            total_failed += 1
    
    # Summary
    print(f"\n{'='*60}")
    print(f"Reindex complete:")
    print(f"  Successfully indexed: {total_indexed}")
    print(f"  Failed: {total_failed}")
    print(f"{'='*60}")
    
    if total_failed > 0:
        print("Warning: Some garments failed to index. Check logs above.", file=sys.stderr)
        return 1
    
    return 0


if __name__ == "__main__":
    sys.exit(main())
