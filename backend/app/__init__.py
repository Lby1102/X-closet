"""X Closet 后端（FastAPI）。

包结构：
    app/shared     02/03 的共享契约（Pydantic 唯一真源）
    app/core       配置、数据库会话、鉴权、错误与响应包装
    app/db         SQLAlchemy 表定义
    app/guozijun   图片上传 / 任务框架 / 天气 / 多日规划（本模块）
    app/api        其他模块的契约占位路由（Mock），以及刘博远模块的联调适配器
    app/main       create_app()

注意：``app`` 是命名空间包，``app.liuboyuan``（刘博远的模块）与本包并存，不需要
在这里 import，避免把别人的实现耦合进骨架。
"""

from __future__ import annotations

__version__ = "1.0.0"
