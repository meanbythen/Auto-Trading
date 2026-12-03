"""因子数据集：Alpha101 经典量价因子 + WorldQuant Alpha158。"""

from __future__ import annotations

from .alpha_101 import ALPHA_FNS, compute_alphas
from .alpha_158 import WQ_FNS, compute_wqs

__all__ = [
    "ALPHA_FNS",
    "compute_alphas",
    "WQ_FNS",
    "compute_wqs",
]
