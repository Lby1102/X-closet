"""X Closet 共享契约包。

``app.shared.models`` 是唯一真源；``contracts`` / ``schemas`` 是同一份内容的别名模块，
因为不同同学的桥接代码可能按不同名字探测（见 ``app/liuboyuan/inspirations.py`` 的
``_SHARED_MODULE_CANDIDATES``）。三个模块导出完全相同的名字，谁都能 import 到。

    from app.shared import Tags, Garment, Job, Envelope
    from app.shared.models import PlanResult
"""

from __future__ import annotations

from . import contracts, models, schemas
from .models import *  # noqa: F401,F403
from .models import __all__ as _MODEL_EXPORTS

__all__ = ["contracts", "models", "schemas", *_MODEL_EXPORTS]
