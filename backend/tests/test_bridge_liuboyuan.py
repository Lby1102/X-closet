"""与刘博远模块的对接验证（四个接入点）。

他的 PR（#1）把自己那半边做完了，并显式留了四个接入点等骨架落地：
    1. ``app.shared`` —— 同名 Pydantic 模型（``Inspiration`` / ``Profile`` 已在探测）；
    2. ``ImageStore`` —— ``add / get / content``；
    3. ``JobRunner``  —— ``submit / register / get`` + ``JobContext``；
    4. ``Api``        —— 九个方法挂到 APIRouter。

前三条在这里用断言钉死：只要他的代码在（本地联调夹具 / PR 合并后），就必须仍然成立。
未合入时整组跳过，不会让干净克隆的测试变红。
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support

from app.core.config import Settings

try:  # 他的模块只在本地联调夹具或 PR 合并后才存在
    from app.liuboyuan.container import build_services as build_liuboyuan_services
    from app.liuboyuan.inspirations import contract_status, shared_contract
    from app.liuboyuan.jobs import JobContext as HisJobContext

    HAS_LIUBOYUAN = True
except Exception:  # pragma: no cover - 干净克隆的正常分支
    HAS_LIUBOYUAN = False

from app.guozijun.jobs import JobContext as MyJobContext

SKIP = unittest.skipUnless(HAS_LIUBOYUAN, "app.liuboyuan 不在（PR #1 未合并）")


class ImageStoreContractTests(unittest.TestCase):
    """接入点 2：我的 ImageService 必须能直接当他的 ImageStore。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="xcloset_bridge_"))
        self.settings = Settings(
            database_url=f"sqlite:///{(self.tmp / 'b.db').as_posix()}",
            media_root=str(self.tmp / "uploads"),
            weather_fixtures="hot",
        )
        from app.guozijun.bootstrap import build_services

        self.services = build_services(self.settings)

    def tearDown(self) -> None:
        self.services.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_three_methods_present_with_same_signature(self):
        images = self.services.images
        self.assertTrue(asyncio.iscoroutinefunction(images.add))
        self.assertTrue(asyncio.iscoroutinefunction(images.get))
        self.assertTrue(asyncio.iscoroutinefunction(images.content))

    def test_upload_then_read_back(self):
        async def scenario():
            image = await self.services.images.add(support.USER, support.JPEG)
            same = await self.services.images.get(support.USER, image.image_id)
            content = await self.services.images.content(support.USER, image.image_id)
            return image, same, content

        image, same, content = asyncio.run(scenario())
        self.assertEqual(image.image_id, same.image_id)
        self.assertEqual(content, support.JPEG)

    @SKIP
    def test_his_recognition_runs_on_my_image_store(self):
        """把他整套服务装配到我的存储上，跑一次真实识别。"""
        liuboyuan = build_liuboyuan_services(image_store=self.services.images)

        async def scenario():
            image = await self.services.images.add(support.USER, support.JPEG)
            return image, await liuboyuan.recognition.analyze(support.USER, image.image_id)

        image, result = asyncio.run(scenario())
        self.assertEqual(result["image_id"], image.image_id)
        self.assertEqual(
            set(result["tags"]),
            {"category", "color", "pattern", "fit", "warmth", "style_tags"},
        )


class SharedContractTests(unittest.TestCase):
    """接入点 1：``app.shared`` 落地后，他的桥接必须自动切到我的模型。"""

    @SKIP
    def test_inspiration_resolves_to_shared_model(self):
        from app.shared.models import Inspiration

        self.assertIs(shared_contract("Inspiration"), Inspiration)

    @SKIP
    def test_profile_resolves_to_shared_model(self):
        from app.shared.models import Profile

        self.assertIs(shared_contract("Profile"), Profile)

    @SKIP
    def test_contract_status_reports_shared_module(self):
        status = contract_status()
        self.assertEqual(status["Inspiration"], "app.shared.models.Inspiration")

    @SKIP
    def test_his_service_returns_shared_instances(self):
        """走一遍他的接口，返回对象应当是我的共享模型实例（不是他本地的等价模型）。"""
        from app.liuboyuan.api import Api, Users
        from app.liuboyuan.container import build_services as build_lb
        from app.shared.models import Inspiration

        bundle = build_lb(image_store=None)
        api: Api = bundle.api
        self.assertIsInstance(api, Api)
        # 直接建一条喜好图，确认转换后是共享模型
        from app.liuboyuan.inspirations import as_contract

        local = bundle.inspirations
        created = asyncio.run(
            local.create(
                support.USER,
                image_id="img_x",
                image_url="/media/img_x.jpg",
                tags=["minimal"],
            )
        )
        self.assertIsInstance(as_contract(created), Inspiration)


class JobRunnerContractTests(unittest.TestCase):
    """接入点 3：``JobContext`` 的属性与方法必须与他的一致，他的 handler 才能直接搬。"""

    def test_context_fields_match(self):
        mine = {field for field in MyJobContext.__dataclass_fields__}
        self.assertTrue({"user_id", "params", "job_id", "job_type", "warnings"} <= mine)

    @SKIP
    def test_context_methods_match(self):
        for name in ("set_stage", "add_warning", "param"):
            self.assertTrue(hasattr(MyJobContext, name), name)
            self.assertTrue(hasattr(HisJobContext, name), name)

    @SKIP
    def test_job_service_has_same_entrypoints(self):
        from app.guozijun.jobs import JobService

        for name in ("submit", "get", "register"):
            self.assertTrue(hasattr(JobService, name), name)

    @SKIP
    def test_his_handler_runs_inside_my_framework(self):
        """把刘博远的识别 handler 形态接到我的 JobService 上，跑一次完整任务。"""
        tmp = Path(tempfile.mkdtemp(prefix="xcloset_bridge2_"))
        try:
            settings = Settings(
                database_url=f"sqlite:///{(tmp / 'c.db').as_posix()}",
                media_root=str(tmp / "uploads"),
                job_backend="polling",
                weather_fixtures="hot",
            )
            from app.guozijun.bootstrap import build_services

            services = build_services(settings)
            self.assertEqual(
                services.handlers["garment_analysis"], "liuboyuan", services.handlers
            )

            async def scenario():
                image = await services.images.add(support.USER, support.JPEG)
                job = await services.jobs.submit(
                    user_id=support.USER,
                    path="/bridge/analyze",
                    job_type="garment_analysis",
                    params={"image_id": image.image_id},
                    idempotency_key="bridge-1",
                )
                done = await services.jobs.execute(job.job_id)
                return image.image_id, done

            image_id, done = asyncio.run(scenario())
            self.assertEqual(done.status.value, "succeeded", done.error)
            self.assertEqual(done.result["image_id"], image_id)
            services.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
