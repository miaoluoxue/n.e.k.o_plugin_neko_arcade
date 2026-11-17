"""GameBrain 配置读取与容错。"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, Optional

log = logging.getLogger("neko_arcade.brain")


def safe_float_config(
    cfg: Dict[str, Any],
    key: str,
    default: float,
    *,
    minimum: Optional[float] = None,
) -> float:
    """读取有限浮点配置；坏值告警并使用默认值，避免阻止插件启动。"""
    raw = cfg.get(key, default)
    try:
        if isinstance(raw, bool):
            raise ValueError("boolean is not a number")
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError("non-finite number")
    except (TypeError, ValueError, OverflowError):
        log.warning("配置 %s 无效，使用默认值 %s", key, default)
        value = float(default)
    if minimum is not None:
        value = max(minimum, value)
    return value


def safe_int_config(
    cfg: Dict[str, Any],
    key: str,
    default: int,
    *,
    minimum: Optional[int] = None,
) -> int:
    """读取整数配置；拒绝 bool、非有限数及无法无损转成整数的对象。"""
    raw = cfg.get(key, default)
    try:
        if isinstance(raw, bool):
            raise ValueError("boolean is not an integer")
        if isinstance(raw, float):
            if not math.isfinite(raw) or not raw.is_integer():
                raise ValueError("not a lossless integer")
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        log.warning("配置 %s 无效，使用默认值 %s", key, default)
        value = int(default)
    if minimum is not None:
        value = max(minimum, value)
    return value


# 兼容原有私有导入路径，避免外部插件或测试因模块拆分失效。
_safe_float_config = safe_float_config
_safe_int_config = safe_int_config
