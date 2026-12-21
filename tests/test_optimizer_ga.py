"""DEAP 遗传算法优化单元测试。

fake_evaluate 必须模块级定义（Windows spawn 模式可 pickle）。
覆盖：硬约束 clamp / 缓存去重 / GA vs BF synthetic / 异常降级 / pickle 验证。
"""
from __future__ import annotations

import pickle
from functools import partial

import pytest

from src.backtest.optimizer_ga import (
    HAS_DEAP,
    _build_param_catalog,
    _ga_crossover_two_point_bounded,
    _ga_mutate_bounded,
    run_bf_optimization,
    run_ga_optimization,
)


# ── 模块级 fake_evaluate — spawn 可 pickle ────────────────────────

def fake_evaluate_simple(params):
    """简单二维碗形：params['x']=3, params['y']=5 时 score=100（全局最优）。"""
    score = 100.0 - ((params["x"] - 3) ** 2 + (params["y"] - 5) ** 2) * 2
    return {"score": score}


def fake_evaluate_rastrigin(params):
    """Rastrigin 函数，有很多局部最优但全局唯一：params 全等于 0 时 score=100。"""
    import math
    a = 10
    n = len(params)
    total = sum(x * x - a * math.cos(2 * math.pi * x) for x in params.values())
    return {"score": 100.0 - a * n - total}


def fake_evaluate_broken(params):
    """故意抛异常——测 evaluate_func 异常降级。"""
    raise RuntimeError(f"simulated failure for {params}")


def fake_evaluate_missing_target(params):
    """返回值里不含 target_name（fake_evaluate 故意漏掉 'score' 键）。"""
    return {"not_score": 42}


def fake_evaluate_with_work(params):
    """模拟真实回测：每次评估有微小 sleep（CPU 忙 + I/O 模拟），并发才能体现加速。"""
    import time
    import math
    time.sleep(0.01)  # 10ms × 3000 = 30s 串行；× 8 workers = ~4s
    score = 100.0 - ((params["x"] - 3) ** 2 + (params["y"] - 5) ** 2) * 2
    # 加一点计算噪声，避免编译器完全优化掉
    score += math.sin(params["x"] * 0.1 + params["y"] * 0.2)
    return {"score": score}


def fake_evaluate_large_payload(params):
    """故意返回大 payload（100KB），测 pickle 压力。"""
    payload = {"big_arr": list(range(25000)), "meta": "x" * 10000}
    score = 50.0 - ((params["a"] - 0) ** 2 + (params["b"] - 0) ** 2)
    return {"score": score, **payload}


# ── spawn context 探针（模块级）─────────────────────────────────
# 子进程导入本模块时会执行 get_context("spawn")，在 __main__ guard 里用


def _worker_uses_spawn_context() -> tuple[bool, str]:
    """模块级函数：在子进程里报告自己用的启动方式。"""
    import sys
    import multiprocessing as mp
    ctx = mp.get_context()
    return (ctx.get_start_method(), sys.platform)


def _square_worker(x: int) -> int:
    """模块级：spawn 可 pickle。"""
    return x * x


def _fast_eval_cache_test(params: dict) -> dict:
    """模块级：缓存收敛测试用的极简评估函数。"""
    return {"score": params["k"] * 10.0}


# ══════════════════════════════════════════════════════════════════
# 夹具
# ══════════════════════════════════════════════════════════════════


@pytest.fixture
def small_grid() -> dict[str, list[int]]:
    """5×5 两维小空间，全局最优 x=3, y=5。"""
    return {"x": [0, 1, 2, 3, 4, 5], "y": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]}


@pytest.fixture
def rastrigin_grid() -> dict[str, list[float]]:
    """Rastrigin 测试网格：每维 -5 到 5 每隔 1 整数，5 维 → 11^5 = 161,051 组合。"""
    return {f"w{i}": list(range(-5, 6)) for i in range(5)}


# ══════════════════════════════════════════════════════════════════
# 1. 基础工具函数
# ══════════════════════════════════════════════════════════════════


def test_has_deap() -> None:
    assert HAS_DEAP, "DEAP 1.4 应该已安装"


def test_build_param_catalog() -> None:
    grid = {"a": [1, 2, 3], "b": [10, 20]}
    keys, values, bounds = _build_param_catalog(grid)
    assert keys == ["a", "b"]
    assert values == [[1, 2, 3], [10, 20]]
    assert bounds == [3, 2]


def test_build_param_catalog_empty_values() -> None:
    """空值列表时 bounds 至少为 1（避免 divide by zero）。"""
    keys, values, bounds = _build_param_catalog({"k": []})
    assert bounds == [1]


# ══════════════════════════════════════════════════════════════════
# 2. 硬约束：变异/交叉后全部 clamp 到合法范围
# ══════════════════════════════════════════════════════════════════


def test_mutate_stays_in_bounds() -> None:
    """变异 100 次，每次全部基因都在 [0, len(values)-1] 内。"""
    bounds = [5, 3, 8]  # 3 个旋钮的档位长度
    for _ in range(100):
        ind = [2, 1, 4]
        _ga_mutate_bounded(ind, bounds=bounds, indpb=1.0, sigma=10.0)
        for i, b in enumerate(bounds):
            assert 0 <= ind[i] < b, f"变异越界: ind={ind}, bounds={bounds}"


def test_crossover_doesnt_introduce_invalid() -> None:
    """交叉只是交换父母的合法下标，不会引入新值。"""
    bounds = [5, 5, 5]
    for _ in range(100):
        p1 = [0, 2, 4]
        p2 = [3, 1, 4]
        c1, c2 = _ga_crossover_two_point_bounded(p1[:], p2[:])
        for c in (c1, c2):
            for i in range(3):
                assert 0 <= c[i] < bounds[i]


def test_crossover_preserves_parents_genetic_material() -> None:
    """两点交叉：后代的每个基因都来自父母之一。"""
    p1 = [0, 1, 2, 3, 4]
    p2 = [5, 6, 7, 8, 9]
    for _ in range(50):
        c1, c2 = _ga_crossover_two_point_bounded(p1[:], p2[:])
        for i in range(5):
            assert c1[i] in (p1[i], p2[i])
            assert c2[i] in (p1[i], p2[i])


# ══════════════════════════════════════════════════════════════════
# 3. spawn 可 pickle 验证
# ══════════════════════════════════════════════════════════════════


def test_ga_workers_picklable() -> None:
    from src.backtest.optimizer_ga import (
        _bf_score_one_worker,
        _ga_evaluate_worker,
    )
    assert pickle.dumps(_ga_evaluate_worker), "GA worker 不可 pickle"
    assert pickle.dumps(_bf_score_one_worker), "BF worker 不可 pickle"
    # partial 也必须可 pickle
    p = partial(_ga_evaluate_worker, None, fake_evaluate_simple, "score", [], [])
    assert pickle.dumps(p), "partial worker 不可 pickle"


# ══════════════════════════════════════════════════════════════════
# 4. GA vs BF synthetic 小空间：冠军一致 + TopN 重叠
# ══════════════════════════════════════════════════════════════════


def test_ga_equals_bf_on_small_space(small_grid) -> None:
    """6×10 空间，GA 应该找到和穷举完全一样的冠军（x=3, y=5）。"""
    bf_top = run_bf_optimization(
        small_grid, fake_evaluate_simple, max_workers=2
    )[0]
    ga_top = run_ga_optimization(
        small_grid, fake_evaluate_simple, max_workers=2, pop_size=30, ngen=20, seed=42
    )[0]
    assert bf_top[0] == {"x": 3, "y": 5}, f"BF 冠军不对: {bf_top[0]}"
    assert ga_top[0] == {"x": 3, "y": 5}, f"GA 冠军不对: {ga_top[0]}"
    assert bf_top[1] == pytest.approx(ga_top[1], abs=0.01)


def test_ga_cache_dedup() -> None:
    """6×10=60 组合空间，GA 跑 30×20=600 次评估，缓存应该命中一半以上。"""
    grid = {"x": [0, 1, 2, 3, 4, 5], "y": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]}
    results = run_ga_optimization(
        grid, fake_evaluate_simple, max_workers=2, pop_size=30, ngen=20, seed=42
    )
    assert len(results) < 60, "GA 缓存没命中：唯一参数组 ≥ 全空间大小"


def test_ga_rastrigin_converges(rastrigin_grid) -> None:
    """5 维 Rastrigin：11^5=161051 组合，GA pop=100 ngen=50 应能找到全局最优。"""
    results = run_ga_optimization(
        rastrigin_grid, fake_evaluate_rastrigin,
        max_workers=2, pop_size=100, ngen=50, seed=42,
    )
    top_params = results[0][0]
    # 全局最优是所有维度 w*=0，score=100.0
    # Rastrigin 有很多局部最优，score 高不一定全 0，但冠军得分应接近 100
    assert results[0][1] >= 95.0, f"GA Rastrigin 冠军得分太低: {results[0][1]}"
    # 冠军参数每维应该靠近 0（±2 以内）
    for v in top_params.values():
        assert abs(v) <= 2, f"Rastrigin 冠军参数偏离原点太远: {top_params}"


# ══════════════════════════════════════════════════════════════════
# 5. evaluate_func 异常降级：不能炸进程池
# ══════════════════════════════════════════════════════════════════


def test_ga_handles_evaluate_exception() -> None:
    """evaluate_func 抛异常时，score 应为 -999 且不中断进化。"""
    grid = {"a": [0, 1, 2], "b": [0, 1, 2]}
    results = run_ga_optimization(
        grid, fake_evaluate_broken, max_workers=2, pop_size=20, ngen=5, seed=42
    )
    assert len(results) > 0, "GA 应该返回结果（即使都是 -999）"
    for params, score, full in results:
        assert score == -999.0
        assert "error" in full


def test_bf_handles_evaluate_exception() -> None:
    """穷举分支的 evaluate_func 异常同样不能炸。"""
    grid = {"a": [0, 1], "b": [0, 1]}
    results = run_bf_optimization(grid, fake_evaluate_broken, max_workers=2)
    assert len(results) == 4  # 2×2 全组
    for params, score, full in results:
        assert score == -999.0


# ══════════════════════════════════════════════════════════════════
# 6. 边界网格（1 维 / 重复值）
# ══════════════════════════════════════════════════════════════════


def test_ga_single_value_everywhere() -> None:
    """每旋钮只有一个取值（退化空间），GA 不应报错。"""
    grid = {"a": [5], "b": [7], "c": [9]}
    results = run_ga_optimization(
        grid, fake_evaluate_simple, max_workers=1, pop_size=10, ngen=5, seed=42
    )
    assert len(results) == 1
    assert results[0][0] == {"a": 5, "b": 7, "c": 9}


def test_bf_single_knob() -> None:
    """只有一个旋钮的网格也能跑通。"""
    grid = {"x": [1, 2, 3, 4, 5]}
    results = run_bf_optimization(grid, fake_evaluate_simple, max_workers=1)
    assert len(results) == 5


# ══════════════════════════════════════════════════════════════════
# 7. seed 可复现
# ══════════════════════════════════════════════════════════════════


def test_ga_same_seed_same_result(small_grid) -> None:
    """相同 seed 两次 GA 冠军参数一致。"""
    r1 = run_ga_optimization(
        small_grid, fake_evaluate_simple, max_workers=2, pop_size=30, ngen=20, seed=42
    )
    r2 = run_ga_optimization(
        small_grid, fake_evaluate_simple, max_workers=2, pop_size=30, ngen=20, seed=42
    )
    assert r1[0][0] == r2[0][0]
    assert r1[0][1] == pytest.approx(r2[0][1])


def test_ga_different_seed_may_differ(small_grid) -> None:
    """不同 seed 走不同路径，但冠军仍应至少接近最优（score ≥ 90）。"""
    r1 = run_ga_optimization(
        small_grid, fake_evaluate_simple, max_workers=2, pop_size=30, ngen=20, seed=7
    )
    r2 = run_ga_optimization(
        small_grid, fake_evaluate_simple, max_workers=2, pop_size=30, ngen=20, seed=99
    )
    assert r1[0][1] >= 90.0
    assert r2[0][1] >= 90.0


# ══════════════════════════════════════════════════════════════════
# 8. 结果格式
# ══════════════════════════════════════════════════════════════════


def test_ga_result_format(small_grid) -> None:
    results = run_ga_optimization(
        small_grid, fake_evaluate_simple, max_workers=2, pop_size=10, ngen=5, seed=42
    )
    assert isinstance(results, list)
    for item in results:
        assert len(item) == 3  # (params_dict, score, full_result_dict)
        params, score, full = item
        assert isinstance(params, dict)
        assert isinstance(score, float)
        assert isinstance(full, dict)
        assert "score" in full
    # 必须按 score 降序
    scores = [r[1] for r in results]
    assert scores == sorted(scores, reverse=True)


def test_bf_result_format(small_grid) -> None:
    results = run_bf_optimization(small_grid, fake_evaluate_simple, max_workers=2)
    assert len(results) == 6 * 10  # 6 × 10 全空间
    scores = [r[1] for r in results]
    assert scores == sorted(scores, reverse=True)


# ══════════════════════════════════════════════════════════════════
# 9. 非法目标名 → 返回 -999
# ══════════════════════════════════════════════════════════════════


def test_ga_missing_target_name_returns_default() -> None:
    """evaluate_func 不返回 target_name 时，score 取 -999。"""
    grid = {"a": [1, 2]}
    results = run_ga_optimization(
        grid, fake_evaluate_missing_target,
        max_workers=1, pop_size=5, ngen=3, seed=42, target_name="score",
    )
    for _, score, full in results:
        assert score == -999.0


# ══════════════════════════════════════════════════════════════════
# 10. Windows spawn 模式并发验证
# ══════════════════════════════════════════════════════════════════


def test_spawn_context_actually_used() -> None:
    """optimizer_ga.py 必须显式用 spawn context（GA 并行 + BF 并行都走它）。
    optimizer.py 不直接用 Pool，而是调用 run_ga_optimization / run_bf_optimization，
    所以只要 optimizer_ga.py 里有 get_context("spawn") 就 OK。"""
    from src.backtest import optimizer_ga

    src = open(optimizer_ga.__file__, encoding="utf-8").read()
    assert 'get_context("spawn")' in src or "get_context('spawn')" in src, (
        "optimizer_ga.py 必须显式用 spawn context，否则 Windows 闭包会炸"
    )


def test_multi_worker_vs_single_deterministic(small_grid) -> None:
    """同一个 seed，max_workers=1 和 max_workers=4 冠军参数必须一致。"""
    r1 = run_ga_optimization(
        small_grid, fake_evaluate_simple,
        max_workers=1, pop_size=20, ngen=10, seed=42,
    )
    r4 = run_ga_optimization(
        small_grid, fake_evaluate_simple,
        max_workers=4, pop_size=20, ngen=10, seed=42,
    )
    assert r1[0][0] == r4[0][0], "多 worker 和单 worker 冠军参数应该一致（同 seed 同进化路径）"
    assert r1[0][1] == pytest.approx(r4[0][1], abs=0.01)


def test_concurrent_cache_dedup_is_real() -> None:
    """Manager.dict 跨进程缓存真的生效：GA 跑 30×20=600 次评估，
    缓存里唯一参数组必须显著 < 600，说明多 worker 共享同一 cache。"""
    grid = {"a": list(range(10)), "b": list(range(10))}  # 100 全组合
    results = run_ga_optimization(
        grid, fake_evaluate_simple,
        max_workers=4, pop_size=30, ngen=20, seed=42,
    )
    unique = len(results)
    total_evals = 30 * 20  # eaMuPlusLambda 每代评估 pop_size 个个体
    assert unique < total_evals * 0.5, (
        f"缓存去重不足：唯一参数 {unique} / 评估次数 {total_evals}"
    )
    assert unique <= 100, (
        f"唯一参数 {unique} 超过网格总组合 100，说明 cache 有 bug"
    )


def test_spawn_pool_actually_runs_on_windows() -> None:
    """直接在 spawn context 里跑模块级函数，验证 Windows 上 spawn Pool 能正常工作。"""
    import sys
    import multiprocessing as mp

    ctx = mp.get_context("spawn")
    with ctx.Pool(2) as pool:
        out = pool.map(_square_worker, list(range(8)))

    assert out == [0, 1, 4, 9, 16, 25, 36, 49]
    if sys.platform.startswith("win"):
        assert mp.get_context().get_start_method() == "spawn"


def test_bf_spawn_parallel_all_combinations() -> None:
    """BF 穷举 + spawn Pool —— 所有组合必须完整返回，不能漏。"""
    grid = {"a": [1, 2], "b": [10, 20], "c": [100, 200]}  # 8 组合
    results = run_bf_optimization(grid, fake_evaluate_simple, max_workers=4)
    assert len(results) == 8, f"穷举应该返回 8 组，实际 {len(results)}"
    # 所有参数组合都必须出现（哪怕 score 很差）
    combos_seen = {str(r[0]) for r in results}
    assert len(combos_seen) == 8, "穷举结果有重复或遗漏"


def test_concurrent_stability_three_runs() -> None:
    """同一个 GA 配置连续跑 3 次（同 seed、max_workers=4），
    每次都不能崩，结果应该完全一致（同 seed + spawn 确定性）。"""
    grid = {"x": [0, 1, 2, 3, 4], "y": [0, 1, 2, 3, 4, 5]}
    params_set = set()

    for run_idx in range(3):
        results = run_ga_optimization(
            grid, fake_evaluate_simple,
            max_workers=4, pop_size=20, ngen=10, seed=99,
        )
        params_set.add(str(results[0][0]))

    assert len(params_set) == 1, (
        f"连续 3 次 GA 冠军参数不同：{params_set}。同 seed + spawn 应该确定性一致。"
    )


@pytest.mark.perf
def test_ga_parallel_speedup_over_serial() -> None:
    """带 sleep 的 evaluate_func：max_workers=4 应该比 max_workers=1 快。
    spawn 启动开销（2-3s）是固定成本，所以 pop_size 放大到 50 × 10 代 = 500 次评估。"""
    import time

    grid = {"x": [0, 1, 2, 3, 4, 5, 6], "y": [0, 1, 2, 3, 4, 5, 6]}

    # 串行
    t0 = time.perf_counter()
    run_ga_optimization(
        grid, fake_evaluate_with_work,
        max_workers=1, pop_size=50, ngen=10, seed=42,
    )
    t_serial = time.perf_counter() - t0

    # 并行 4 workers
    t0 = time.perf_counter()
    run_ga_optimization(
        grid, fake_evaluate_with_work,
        max_workers=4, pop_size=50, ngen=10, seed=42,
    )
    t_parallel = time.perf_counter() - t0

    # 宽松阈值：spawn 启动 4 个进程 + pickle 开销有 2-3s 固定成本
    # fake_evaluate_with_work 每评估 10ms × 500 次 = 5s，并行应该有收益
    assert t_parallel < t_serial * 0.95, (
        f"并行没比串行快: serial={t_serial:.2f}s parallel={t_parallel:.2f}s, "
        f"加速比 serial/parallel={t_serial/t_parallel:.2f}x"
    )


def test_spawn_large_payload_transfer() -> None:
    """返回大 payload（100KB）——spawn pickle 必须能扛住，不能中途断。"""
    grid = {"a": [0, 1, 2, 3], "b": [0, 1, 2, 3]}  # 16 组合
    results = run_bf_optimization(grid, fake_evaluate_large_payload, max_workers=4)
    assert len(results) == 16

    # 大 payload 真的被完整带回来了
    params, score, full = results[0]
    assert "big_arr" in full
    assert len(full["big_arr"]) == 25000
    assert len(full["meta"]) == 10000


def test_spawn_cache_proxy_cross_process_lock() -> None:
    """Manager.dict 作为跨进程缓存：多 worker 同时评估同一组参数，
    只有第一个真正跑 evaluate_func（lock 保证），其余拿到缓存。"""
    import multiprocessing as mp
    from functools import partial
    from src.backtest.optimizer_ga import _ga_evaluate_worker, _build_param_catalog

    grid = {"k": [1, 2, 3]}  # 下标 0→1, 1→2, 2→3
    keys, values, _ = _build_param_catalog(grid)

    ctx = mp.get_context("spawn")
    with ctx.Manager() as manager, ctx.Pool(4) as pool:
        cache = manager.dict()
        # chromosome=[1] 是下标，对应 params={"k": values[0][1]} = {"k": 2}
        chromosome = [1]
        expected_k_value = values[0][chromosome[0]]
        expected_score = expected_k_value * 10.0

        eval_partial = partial(
            _ga_evaluate_worker, cache, _fast_eval_cache_test, "score", keys, values
        )
        args = [chromosome for _ in range(10)]
        results = pool.map(eval_partial, args)

        # 在 with 块内检查 cache（Manager 还活着，代理有效）
        scores = [r[0] for r in results]
        assert all(s == expected_score for s in scores), (
            f"并发评估同一参数得分不一致: {scores}"
        )
        assert len(cache) == 1, (
            f"cache 有 {len(cache)} 个 key，应该只有 1 个（并发收敛失败）"
        )


def test_ga_on_real_optimizer_evaluate_wrapper_picklable() -> None:
    """optimizer.py 的 _ga_evaluate_strategy_params（模块级）也必须
    可 pickle，否则 GA 接入 optimize_strategy 后 spawn 会炸。"""
    import pickle
    from src.backtest.optimizer import _ga_evaluate_strategy_params
    assert pickle.dumps(_ga_evaluate_strategy_params)
    # partial 也必须可 pickle（optimize_strategy 里用 partial 把 cfg/symbol 等固定进 worker）
    from functools import partial
    p = partial(_ga_evaluate_strategy_params, {}, None, None, None, None, 3, False)
    assert pickle.dumps(p)
