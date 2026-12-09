"""
RPC 分布式回测：multiprocessing.Pool 在本机多核并行跑参数网格。

路线图 3.4.2 落地。零新依赖（Python 标准库 multiprocessing）。

设计选择：
- 纯 multiprocessing.Pool + pickle，不引 ZeroMQ broker-worker
- worker 函数 `_run_backtest_task` 是模块级函数（Windows 上必须可 pickle）
- 每个 task 独立调用 src.backtest.engine.run_backtest
- 主进程收集 BacktestResult 里的关键绩效指标拼成 DataFrame
"""

from __future__ import annotations

import copy
import itertools
import multiprocessing as mp
from dataclasses import dataclass, field
from typing import Any

import pandas as pd


# ── Worker ────────────────────────────────────────────────────────────────────
# multiprocessing 在 Windows 上要求 worker 必须是模块级可 pickle 的函数，
# 不能是 DistributedBacktestClient 的实例方法。

def _run_backtest_task(task: dict[str, Any]) -> dict[str, Any]:
    """单个 worker 进程跑一次回测。task dict 就是 run_backtest 的 kwargs。

    返回扁平 dict（含 run_id + 关键绩效指标），避免 BacktestResult 太大难 pickle。
    """
    from src.backtest.rollover import dispatch_backtest

    # 深拷贝 cfg 避免多个 worker 共享同一个 dict
    cfg_copy = copy.deepcopy(task["cfg"])
    kwargs = {k: v for k, v in task.items() if k != "cfg"}
    kwargs["cfg"] = cfg_copy

    run_id = kwargs.get("run_id") or f"worker_{mp.current_process().pid}"
    kwargs["run_id"] = run_id

    try:
        # 与本机研究入口一致：主力代号走换月，固定合约直跑。
        result = dispatch_backtest(**kwargs)
        # 提取关键指标（BacktestResult 的绩效部分在 result.metrics 或 result.performance 里）
        perf = getattr(result, "metrics", None) or getattr(result, "performance", None) or {}
        record: dict[str, Any] = {"run_id": run_id, "status": "ok"}
        record.update(_flatten_perf(perf))
        # 也把 result 里直接能访问的字段拿一下（如 total_trades, final_equity）
        for field_name in ("total_trades", "final_equity", "initial_capital"):
            if hasattr(result, field_name):
                record[field_name] = getattr(result, field_name)
        return record
    except Exception as exc:  # noqa: BLE001
        return {"run_id": run_id, "status": "error", "error": str(exc)}


def _flatten_perf(perf: Any) -> dict[str, Any]:
    """把 BacktestResult.metrics / performance dataclass 压平成 dict。"""
    if perf is None:
        return {}
    if isinstance(perf, dict):
        return {k: v for k, v in perf.items() if isinstance(v, (int, float, str, bool)) or v is None}
    # dataclass 或带 __dict__ 的对象
    d: dict[str, Any] = {}
    for attr in ("sharpe", "sortino", "calmar", "max_drawdown", "win_rate", "profit_factor",
                 "total_return", "annual_return", "volatility", "total_trades"):
        if hasattr(perf, attr):
            val = getattr(perf, attr)
            if isinstance(val, (int, float, str, bool)) or val is None:
                d[attr] = val
    return d


# ── Client ────────────────────────────────────────────────────────────────────

@dataclass
class DistributedBacktestClient:
    """multiprocessing.Pool 封装：参数网格 → 并行回测 → 绩效 DataFrame。

    用法::

        client = DistributedBacktestClient(num_workers=4)
        grid = client.make_grid(
            cfg=base_cfg,
            param_space={
                "engine": ["trend_follow", "multi_factor"],
                "atr_stop_mult": [1.5, 2.0, 2.5],
                "volume": [1, 2],
            },
            symbol="rb2505",
            start_date="2022-01-01",
            end_date="2024-12-31",
        )
        results = client.run(grid)
        print(results)  # DataFrame: run_id | engine | atr_stop_mult | volume | sharpe | max_drawdown | ...
        client.shutdown()
    """

    num_workers: int = 4
    pool: mp.pool.Pool | None = field(default=None, repr=False)

    # ── 生命周期 ──────────────────────────────────────────────────────────

    def launch(self, num_workers: int | None = None) -> None:
        if self.pool is not None:
            return
        n = num_workers or self.num_workers
        self.pool = mp.Pool(processes=n)

    def shutdown(self) -> None:
        if self.pool is not None:
            self.pool.close()
            self.pool.join()
            self.pool = None

    def __enter__(self) -> "DistributedBacktestClient":
        self.launch()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.shutdown()

    # ── 参数网格 ──────────────────────────────────────────────────────────

    @staticmethod
    def make_grid(
        *,
        cfg: dict[str, Any],
        param_space: dict[str, list[Any]],
        symbol: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        bars_signal: Any = None,
        bars_trail: Any = None,
        **fixed_kwargs: Any,
    ) -> list[dict[str, Any]]:
        """参数空间笛卡尔积 → task 列表。

        param_space keys 可以是：
        - run_backtest 的顶层参数（engine / symbol / start_date / end_date / volume / warmup ...）
        - cfg 里的配置路径（用点号分隔，如 "strategy.multi_factor.atr_stop_mult"）

        每个 task dict 可以直接给 `_run_backtest_task`。
        """
        keys = list(param_space.keys())
        values = [param_space[k] for k in keys]
        grid: list[dict[str, Any]] = []

        for combo in itertools.product(*values):
            params = dict(zip(keys, combo))
            task_cfg = copy.deepcopy(cfg)
            top_level_kwargs: dict[str, Any] = {}

            for key, val in params.items():
                if "." in key:
                    # cfg 路径: "strategy.multi_factor.atr_stop_mult"
                    parts = key.split(".")
                    _nested_set(task_cfg, parts, val)
                else:
                    # run_backtest 顶层参数
                    top_level_kwargs[key] = val

            task: dict[str, Any] = {"cfg": task_cfg}
            if symbol is not None:
                task["symbol"] = symbol
            if start_date is not None:
                task["start_date"] = start_date
            if end_date is not None:
                task["end_date"] = end_date
            if bars_signal is not None:
                task["bars_signal"] = bars_signal
            if bars_trail is not None:
                task["bars_trail"] = bars_trail
            task.update(top_level_kwargs)
            task.update(fixed_kwargs)
            grid.append(task)

        return grid

    # ── 执行 ──────────────────────────────────────────────────────────────

    def run(self, grid: list[dict[str, Any]]) -> pd.DataFrame:
        """并行跑参数网格 → 返回绩效 DataFrame（每行一个 run）。"""
        if self.pool is None:
            self.launch()

        results = self.pool.map(_run_backtest_task, grid)

        # 拼接成 DataFrame
        # 首先把 grid 里的 param_space 值也带进来（方便后面看哪个参数组合好）
        rows: list[dict[str, Any]] = []
        for task, result in zip(grid, results):
            row: dict[str, Any] = {}
            # 提取 cfg 里有变动的参数（简化：把顶层 kwargs 和 cfg 里叶子节点都列出来）
            row.update({k: v for k, v in task.items() if k != "cfg" and isinstance(v, (int, float, str, bool))})
            row.update(result)
            rows.append(row)

        return pd.DataFrame(rows)


# ── 工具 ────────────────────────────────────────────────────────────────────

def _nested_set(d: dict[str, Any], path: list[str], value: Any) -> None:
    """沿 path 逐级 set dict，不存在就创建空 dict。"""
    current = d
    for key in path[:-1]:
        if key not in current or not isinstance(current[key], dict):
            current[key] = {}
        current = current[key]
    current[path[-1]] = value


__all__ = [
    "DistributedBacktestClient",
    "_run_backtest_task",
]
