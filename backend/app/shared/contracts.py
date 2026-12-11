"""``app.shared.contracts`` —— 与 ``app.shared.models`` 完全等价的别名模块。

有些模块按 ``app.shared.contracts`` 探测共享契约（见 ``app/liuboyuan`` 的桥接实现），
这里做一次整体再导出，保证三种名字都能拿到同一批 Pydantic 模型。
"""

from __future__ import annotations

from .models import *  # noqa: F401,F403
from .models import __all__ as _EXPORTS

__all__ = list(_EXPORTS)
