"""精确对照：程序 EMA 值 vs 同花顺值（fu2703 2026-12-07 15:00 15m K 线）"""
import sys
sys.path.insert(0, "d:/Auto-Trading")

import pandas as pd
import numpy as np


def ema_pandas(close: pd.Series, period: int) -> pd.Series:
    """程序实际使用的 EMA 算法：ewm(span=period, adjust=False)。"""
    return close.ewm(span=period, adjust=False).mean()


def ema_metastock(close_array: np.ndarray, period: int) -> np.ndarray:
    """同花顺/通达信用的 MetaStock EMA：EMA = (close × 2 + prev_ema × (period-1)) / (period+1)。"""
    k = 2.0 / (period + 1)
    ema = np.empty(len(close_array))
    ema[0] = float(close_array[0])
    for i in range(1, len(close_array)):
        ema[i] = float(close_array[i]) * k + ema[i - 1] * (1 - k)
    return ema


def ema_pandas_adjust(close: pd.Series, period: int) -> pd.Series:
    """Pandas adjust=True 版本（部分平台用）。"""
    return close.ewm(span=period, adjust=True).mean()


def main():
    # 先用程序自己的数据源来算
    from src.data.tq_source import fetch_frames, _get_api
    from src.data.tq_source import config_symbol_from_tq, main_contract

    # 尝试直接读取本地已有的K线缓存
    import os
    # 先跑一次策略的 evaluate 来拿 bars

    # 方案：直接 import 策略让它跑完 K 线加载
    print("=== 方案：直接读天勤 K 线并计算 EMA ===")
    print()

    # 用 KlineProvider 的缓存目录
    from pathlib import Path
    cache_dir = Path.home() / ".auto-trading" / "kline"
    if cache_dir.exists():
        print(f"缓存目录存在: {cache_dir}")
        for f in sorted(cache_dir.glob("**/*"))[-10:]:
            print(f"  {f}")
    else:
        print(f"缓存目录不存在: {cache_dir}")

    # 直接从天勤拉
    try:
        bars_map = fetch_frames(["SHFE.fu2703"], period="15分钟", limit=300)
        bars = bars_map.get("SHFE.fu2703")
        if bars is None:
            print("天勤没返回数据")
            return
        print(f"\n=== 天勤 fu2703 15m K 线 ===")
        print(f"总数: {len(bars)} 根")
        print()

        close = pd.to_numeric(bars["close"], errors="coerce").astype(float)

        # 找到 2026-12-07 15:00 那根
        target_idx = None
        for i, ts in enumerate(bars.index):
            ts_str = str(ts)
            if "2026-12-07 15:00" in ts_str or "2026-12-07 15:15" in ts_str:
                target_idx = i
                print(f"找到目标 K 线: index={i}, time={ts_str}")
                break

        if target_idx is None:
            # 取最新那根（夜盘已开盘的数据）
            # 15:00 那根应该是夜盘前的最后一根已收盘 K 线
            # 但现在可能已经是 21:xx 之后了，最新的是夜盘的
            # 让我们取 trigger = -2（上一根已收盘）并打印最近 10 根时间
            print("\n最近 10 根 K 线时间:")
            for i in range(-10, 0):
                ts = bars.index[i]
                c = float(close.iloc[i])
                print(f"  [{i}] {ts}  close={c}")
            # 用户说的 15:00 那根 = trigger_idx 在夜盘前
            # 现在夜盘已经开了，15:00 是较早的一根
            for i, ts in enumerate(bars.index):
                if str(ts).startswith("2026-12-07 15:00"):
                    target_idx = i
                    print(f"\n找到 15:00 K线 index={i}")
                    break
            if target_idx is None:
                print("\n没找到精确的 15:00，取当天最后一根 15:xx 的")
                for i, ts in enumerate(bars.index):
                    ts_str = str(ts)
                    if "2026-12-07" in ts_str and "15:" in ts_str:
                        target_idx = i
                if target_idx is None:
                    # 取策略 evaluate 用的那个时刻（信号触发用的是上一根已收盘）
                    target_idx = -2
                    print(f"取 trigger_idx={target_idx}")

        print(f"\n=== 计算 EMA (Pandas adjust=False, 程序实际使用) ===")

        # 算多种 EMA 对照
        for period in [5, 10, 20, 60, 120]:
            ema_pd = ema_pandas(close, period)
            ema_ms = ema_metastock(close.values, period)
            ema_pd_adj = ema_pandas_adjust(close, period)
            print(f"\nEMA{period}:")
            print(f"  Pandas adjust=False (程序): {float(ema_pd.iloc[target_idx]):.6f}")
            print(f"  MetaStock 同花顺标准:     {ema_ms[target_idx]:.6f}")
            print(f"  Pandas adjust=True:       {float(ema_pd_adj.iloc[target_idx]):.6f}")
            diff = abs(float(ema_pd.iloc[target_idx]) - ema_ms[target_idx])
            if diff < 0.01:
                print(f"  → 差距 {diff:.6f}（可忽略）")
            else:
                print(f"  ⚠️ 差距 {diff:.4f}！Pandas 和 MetaStock 不一样！")

        print(f"\n=== 目标 K 线 close 和 EMA 相对位置 ===")
        c = float(close.iloc[target_idx])
        e5 = float(ema_pandas(close, 5).iloc[target_idx])
        e10 = float(ema_pandas(close, 10).iloc[target_idx])
        e20 = float(ema_pandas(close, 20).iloc[target_idx])
        e60 = float(ema_pandas(close, 60).iloc[target_idx])
        e120 = float(ema_pandas(close, 120).iloc[target_idx])
        print(f"close={c}")
        print(f"EMA5  ={e5:.6f}  close-EMA5={c-e5:.4f}")
        print(f"EMA10 ={e10:.6f}  close-EMA10={c-e10:.4f}")
        print(f"EMA20 ={e20:.6f}  close-EMA20={c-e20:.4f}")
        print(f"EMA60 ={e60:.6f}  close-EMA60={c-e60:.4f}")
        print(f"EMA120={e120:.6f}  close-EMA120={c-e120:.4f}")

        # 方向判定
        print(f"\n=== _entry_side 关键值 ===")
        print(f"EMA60 - EMA120 = {e60 - e120:.4f}")
        pct = abs(e60 - e120) / max(abs(e120), 1.0) * 100
        print(f"gap_pct = {pct:.4f}%")
        print(f"EMA60 > EMA120: {e60 > e120}")
        print(f"EMA5 > EMA10 > EMA20: {e5 > e10 > e20}")

    except Exception as exc:
        import traceback
        traceback.print_exc()
        print(f"\n天勤拉失败: {exc}")
        print("需要填 data.tq.user 和密码")


if __name__ == "__main__":
    main()
