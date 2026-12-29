"""
遗传算法参数优化（DEAP）

和 grid search 对比：
  - 网格搜索 O(N^d) 暴力；GA 从 100 个体开始，30 代后收敛到优质参数区
  - 10 维空间每维 5 档 = 976 万组合；GA 跑 3000 次评估（100×30），快 3000x
  - 硬约束：染色体是「grid 取值下标」，变异后自动 clamp 到合法范围，从编码层杜绝不可行解

核心借鉴 VnPy vnpy/trader/optimize.py 的 run_ga_optimization：
  - eaMuPlusLambda 多代进化
  - Manager.dict 跨进程缓存，同一组参数不重复评估
  - multiprocessing.Pool + partial(func, ...) 并行评估（spawn 模式可 pickle）
  - tqdm 进度条

参数空间必须是离散档位（和 optimizer.grid_for_engine 保持一致），
所以染色体编码为 list[int]：每个基因是 grid 里对应旋钮取值的下标。

用法：
    from src.backtest.optimizer_ga import run_ga_optimization

    results = run_ga_optimization(
        grid={"fast": [5, 10, 20, 30], "slow": [50, 100, 150, 200, 300]},
        evaluate_func=my_evaluator,     # 模块级 callable，spawn 可 pickle
        target_name="score",
        max_workers=4,
        pop_size=100,
        ngen=30,
    )
    # results: list[tuple[dict[str, Any], float, dict[str, Any]]]
    #   (params_dict, score, full_evaluation_dict)，按 score 降序
"""

from __future__ import annotations

import random
from functools import partial
from itertools import product
from multiprocessing import get_context
from multiprocessing.context import BaseContext
from multiprocessing.managers import DictProxy
from typing import Any, Callable
from time import perf_counter

from loguru import logger

try:
    from deap import base, creator, tools, algorithms  # type: ignore
    HAS_DEAP = True
except ImportError:
    HAS_DEAP = False

try:
    from tqdm import tqdm
    HAS_TQDM = True
except ImportError:
    HAS_TQDM = False


# ── DEAP 类型只在模块加载时注册一次 ──────────────────────────────
# Windows spawn 模式下子进程也会执行模块级代码，需要幂等
if HAS_DEAP:
    try:
        creator.create("GAFitnessMax", base.Fitness, weights=(1.0,))
    except Exception:
        pass
    try:
        creator.create("GAIndividual", list, fitness=creator.GAFitnessMax)
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════
# 模块级并行 worker — 必须是模块级函数，Windows spawn 可 pickle
# ══════════════════════════════════════════════════════════════════


def _ga_evaluate_worker(
    cache: DictProxy,
    evaluate_func: Callable[..., dict[str, Any]],
    target_name: str,
    keys: list[str],
    values: list[list[Any]],
    chromosome: list[int],
) -> tuple[float]:
    """
    GA 个体评估（模块级，spawn 可 pickle）。
    跨进程共享 cache，同一组参数不重复跑回测。
    """
    # 硬约束修复：变异/交叉后的下标 clamp 到合法范围
    bounded = [
        max(0, min(int(chromosome[i]), max(len(values[i]), 1) - 1))
        for i in range(len(chromosome))
    ]
    key = tuple(bounded)
    if key in cache:
        score, _full = cache[key]
        return (score,)

    params: dict[str, Any] = {}
    for i, key_name in enumerate(keys):
        idx = bounded[i]
        params[key_name] = values[i][idx] if values[i] else None

    try:
        result = evaluate_func(params)
        score = float(result.get(target_name, -999.0))
    except Exception as exc:  # noqa: BLE001 — 回测异常不能炸进程池
        score = -999.0
        result = {"error": str(exc), target_name: score}

    cache[key] = (score, (params, result))
    return (score,)


def _bf_score_one_worker(
    evaluate_func: Callable[..., dict[str, Any]],
    target_name: str,
    params: dict[str, Any],
) -> tuple[dict[str, Any], float, dict[str, Any]]:
    """
    穷举评估（模块级，spawn 可 pickle）。
    注意 params 作为一个可 pickle 的 dict 单独传入。
    """
    try:
        result = evaluate_func(params)
        score = float(result.get(target_name, -999.0))
    except Exception as exc:  # noqa: BLE001
        score = -999.0
        result = {"error": str(exc), target_name: score}
    return params, score, result


# ══════════════════════════════════════════════════════════════════
# 遗传算子（也必须模块级，因为 toolbox.register 需要可 pickle 的函数）
# ══════════════════════════════════════════════════════════════════


def _ga_mutate_bounded(
    individual: list[int],
    bounds: list[int],
    indpb: float = 1.0,
    sigma: float = 1.0,
) -> tuple[list[int]]:
    """
    每维独立高斯变异 + clamp。硬约束修复：变异后超出合法范围自动拉回。
    indpb=1.0 表示进入变异池的个体全部基因独立按高斯扰动。
    """
    size = len(individual)
    for i in range(size):
        if random.random() < indpb:
            lower = 0
            upper = max(bounds[i], 1) - 1
            mutated = int(round(individual[i] + random.gauss(0, sigma)))
            individual[i] = max(lower, min(mutated, upper))
    return (individual,)


def _ga_crossover_two_point_bounded(
    ind1: list[int],
    ind2: list[int],
) -> tuple[list[int], list[int]]:
    """两点交叉，后代天然是父母合法下标子集，不需要额外 clamp。"""
    size = min(len(ind1), len(ind2))
    if size < 2:
        return ind1, ind2
    a, b = sorted(random.sample(range(size), 2))
    ind1[a:b], ind2[a:b] = ind2[a:b], ind1[a:b]
    return ind1, ind2


# ══════════════════════════════════════════════════════════════════
# 公共辅助
# ══════════════════════════════════════════════════════════════════


def _build_param_catalog(
    grid: dict[str, list[Any]],
) -> tuple[list[str], list[list[Any]], list[int]]:
    """把 grid 拆成 keys / values / 每档长度 bounds。"""
    keys = list(grid.keys())
    values = [list(v) for v in grid.values()]
    bounds = [max(len(v), 1) for v in values]
    return keys, values, bounds


# ══════════════════════════════════════════════════════════════════
# 主入口
# ══════════════════════════════════════════════════════════════════


def run_ga_optimization(
    grid: dict[str, list[Any]],
    evaluate_func: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    target_name: str = "score",
    max_workers: int | None = None,
    pop_size: int = 100,
    ngen: int = 30,
    cxpb: float = 0.95,
    mutpb: float = 0.05,
    indpb: float = 1.0,
    output: Callable[[str], None] | None = None,
    seed: int | None = None,
    cancel: Callable[[], bool] | None = None,
) -> list[tuple[dict[str, Any], float, dict[str, Any]]]:
    """
    执行遗传算法参数优化。

    Args:
        grid: 参数网格，和 optimizer.grid_for_engine 返回格式一致
        evaluate_func: 评估函数（**必须模块级定义**，spawn 模式可 pickle）
        target_name: 目标字段名，默认 "score"
        max_workers: 并行 worker 数，None = 自动
        pop_size: 每代个体数（默认 100）
        ngen: 迭代代数（默认 30）
        cxpb: 交叉概率（默认 0.95）
        mutpb: 个体变异概率（默认 0.05）
        indpb: 每基因独立变异概率（默认 1.0 = 进入变异池的个体全部基因变异）
        output: 进度输出函数（默认 logger.info）
        seed: 随机种子（默认 None = 不固定）

    Returns:
        list[tuple[params_dict, score, full_result_dict]] — 按 score 降序
    """
    if not HAS_DEAP:
        raise RuntimeError("DEAP 未安装。请 pip install deap 后重试。")

    def _print(msg: str) -> None:
        if output is not None:
            output(msg)
        else:
            logger.info(msg)

    # ── 准备参数空间 ─────────────────────────────────────
    keys, values, bounds = _build_param_catalog(grid)
    total_combos = 1
    for b in bounds:
        total_combos *= max(b, 1)

    _print(f"GA 参数空间: {len(keys)} 个旋钮, 理论组合 {total_combos:,}")
    _print(f"GA 超参: pop={pop_size}, ngen={ngen}, cxpb={cxpb}, mutpb={mutpb}, indpb={indpb}")

    if seed is not None:
        random.seed(seed)

    if max_workers is None:
        import os as _os
        max_workers = min(_os.cpu_count() or 4, 16)

    _print(f"GA 并行 worker: {max_workers}")

    # ── DEAP toolbox（模块级函数 + partial，spawn 可 pickle）──
    toolbox = base.Toolbox()

    # 个体生成：每基因随机取 [0, bounds[i]-1] 的整数下标
    def _random_gene(_bounds=bounds) -> int:
        return random.randint(0, max(_bounds[0], 1) - 1)  # 占位，下面会覆盖

    # 直接覆盖：lambda 捕获 bounds（这行在父进程，不需要 pickle）
    toolbox.register(
        "individual",
        tools.initIterate,
        creator.GAIndividual,
        lambda _bounds=bounds: [random.randint(0, max(b, 1) - 1) for b in _bounds],
    )
    toolbox.register("population", tools.initRepeat, list, toolbox.individual)

    toolbox.register("mate", _ga_crossover_two_point_bounded)
    toolbox.register("mutate", _ga_mutate_bounded, bounds=bounds, indpb=indpb)
    toolbox.register("select", tools.selTournament, tournsize=3)

    # ── 跨进程缓存 + 并行评估（Pool.map + partial）────────
    ctx: BaseContext = get_context("spawn")
    start = perf_counter()

    with ctx.Manager() as manager, ctx.Pool(max_workers) as pool:
        cache = manager.dict()

        # partial(_ga_evaluate_worker, cache, evaluate_func, target_name, keys, values)
        # 是可 pickle 的（因为 _ga_evaluate_worker 是模块级，cache 是 Manager.dict 代理）
        evaluate_partial = partial(
            _ga_evaluate_worker,
            cache,
            evaluate_func,
            target_name,
            keys,
            values,
        )
        toolbox.register("evaluate", evaluate_partial)

        def _cancelable_map(func: Callable[..., Any], iterable: Any) -> Any:
            # DEAP 每代通过 toolbox.map 下发个体；在两代之间响应停止请求。
            if cancel is not None and cancel():
                from src.utils.cancel import PipelineCancelled

                raise PipelineCancelled()
            return pool.map(func, iterable)

        toolbox.register("map", _cancelable_map)

        # ── 运行 eaMuPlusLambda ─────────────────────────────
        mu = max(1, int(pop_size * 0.8))
        lambda_ = pop_size

        pop = toolbox.population(pop_size)

        algorithms.eaMuPlusLambda(
            pop, toolbox, mu, lambda_, cxpb, mutpb, ngen, verbose=True,
        )

        elapsed = perf_counter() - start
        _print(f"GA 进化完成，耗时 {int(elapsed)}s，缓存 {len(cache)} 组唯一参数")

        # ── 取 cache 里全部结果按 score 排序 ────────────────
        results: list[tuple[dict[str, Any], float, dict[str, Any]]] = []
        for _chrom, (score, (params, full_result)) in cache.items():
            results.append((params, float(score), full_result))

        results.sort(key=lambda t: t[1], reverse=True)
        return results


def run_bf_optimization(
    grid: dict[str, list[Any]],
    evaluate_func: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    target_name: str = "score",
    max_workers: int | None = None,
    output: Callable[[str], None] | None = None,
    seed: int | None = None,
) -> list[tuple[dict[str, Any], float, dict[str, Any]]]:
    """
    暴力穷举 + 并行评估。参数空间 ≤ 10000 组时用这个，比 GA 简单透明。

    返回格式和 run_ga_optimization 一致，方便上层交替使用。
    """
    def _print(msg: str) -> None:
        if output is not None:
            output(msg)
        else:
            logger.info(msg)

    keys = list(grid.keys())
    values = [list(v) for v in grid.values()]
    settings = [dict(zip(keys, combo, strict=False)) for combo in product(*values)]

    _print(f"穷举参数空间: {len(keys)} 个旋钮, 共 {len(settings)} 组")

    if max_workers is None:
        import os as _os
        max_workers = min(_os.cpu_count() or 4, 16)

    _print(f"穷举并行 worker: {max_workers}")

    # 用 partial 把 evaluate_func/target_name 固定进模块级 worker
    worker = partial(_bf_score_one_worker, evaluate_func, target_name)

    ctx: BaseContext = get_context("spawn")
    start = perf_counter()

    results: list[tuple[dict[str, Any], float, dict[str, Any]]] = []
    with ctx.Pool(max_workers) as pool:
        it = pool.map(worker, settings)
        if HAS_TQDM:
            it = tqdm(it, total=len(settings))
        results = list(it)

    elapsed = perf_counter() - start
    results.sort(key=lambda t: t[1], reverse=True)
    _print(f"穷举完成，耗时 {int(elapsed)}s")
    return results
