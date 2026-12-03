"""src.distributed 子包：分布式回测（路线图 3.4.2，multiprocessing.Pool）。"""

from .client import DistributedBacktestClient

__all__ = [
    "DistributedBacktestClient",
]
