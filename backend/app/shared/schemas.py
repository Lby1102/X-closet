"""``app.shared.schemas`` —— 与 ``app.shared.models`` 完全等价的别名模块。

兼容第三方按 ``schemas`` 命名的习惯，内容与 ``models`` 一致。
"""

from __future__ import annotations

from .models import *  # noqa: F401,F403
from .models import __all__ as _EXPORTS

__all__ = list(_EXPORTS)
