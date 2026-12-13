"""Read one owned image with the same assembly as the independent Worker."""
import argparse
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from app.core.config import Settings
from app.db.models import ImageRow
from app.guozijun.worker import build_worker_service


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True)
    parser.add_argument("--image-id", required=True)
    args = parser.parse_args()
    settings = Settings()
    services = build_worker_service(settings)
    try:
        image = await services.images.get(args.user, args.image_id)
        content = await services.images.content(args.user, args.image_id)
        with services.db.session() as session:
            row = session.scalar(select(ImageRow).where(ImageRow.user_id == args.user, ImageRow.image_id == args.image_id))
            key = row.storage_key
        print(json.dumps({"pid": os.getpid(), "image_id": image.image_id, "image_url": image.image_url,
                          "storage_key": key, "media_root": str(settings.resolved_media_root.resolve()),
                          "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
                          "storage_class": type(services.images.storage).__name__}, ensure_ascii=False))
    finally:
        await services.weather.aclose()
        services.close()


if __name__ == "__main__":
    asyncio.run(main())
