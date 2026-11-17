"""诸天修仙的职责拆分 Mixin。"""

from .combat import XiuxianCombatMixin
from .companion import XiuxianCompanionMixin
from .economy import XiuxianEconomyMixin
from .growth import XiuxianGrowthMixin
from .progression import XiuxianProgressionMixin
from .sect import XiuxianSectMixin
from .world import XiuxianWorldMixin

__all__ = [
    "XiuxianGrowthMixin",
    "XiuxianSectMixin",
    "XiuxianWorldMixin",
    "XiuxianCombatMixin",
    "XiuxianEconomyMixin",
    "XiuxianCompanionMixin",
    "XiuxianProgressionMixin",
]
