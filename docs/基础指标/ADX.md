# ADX（平均趋向指数）完整算法（Wilder原版，标准14周期）
> ADX只衡量**趋势强度，不判断涨跌方向**；整套体系：`\(+DM\) / -DM → TR → ATR → +DI / -DI → DX → ADX`
> 平滑方式是 **Wilder平滑（修正移动平均 SMMA）**，不是EMA/SMA，这是很多代码踩坑点

## 符号定义
$H_t$：当前K线最高价；$L_t$：当前最低价；$C_{t-1}$：前一根收盘价
$H_{t-1},L_{t-1}$：前一根高低价；周期 $\(N=14\)$（默认）

---
## 步骤1：计算单根K线 \(+DM\)、-DM（方向动量）
$$
\begin{align*}
\(+DM\)_t &= H_t - H_{t-1} \\
-DM_t &= L_{t-1} - L_t
\end{align*}
$$
规则：
1. 如果 $\(+DM\)_t > -DM_t$ 且 $\(+DM\)_t>0$：本根 $\(+DM\)$ 取上面差值，$-DM=0$
2. 如果 $-DM_t > \(+DM\)_t$ 且 $-DM_t>0$：本根 $-DM$ 取上面差值，$\(+DM\)=0$
3. 其余情况（高低都没有向外突破前一根区间）：$\(+DM\)_t=0,\ -DM_t=0$

> ✅ 一句话：只有价格突破前一根高低点才产生方向动量；内部震荡时DM=0

## 步骤2：真实波幅 TR（True Range）
$$
TR_t = \max\big( H_t-L_t,\ |H_t-C_{t-1}|,\ |L_t-C_{t-1}| \big)
$$
取三者最大值：实体振幅、上影跳空、下影跳空

## 步骤3：Wilder平滑（SMMA，递归式）
对 \(+DM\)、-DM、TR 做N周期Wilder平滑，得到平滑值 $\(+DM\)_{sm},\ -DM_{sm},\ TR_{sm}$
- 初始化（前N根）：直接求和取平均
$$
X_{sm,init} = \frac{1}{N}\sum_{i=1}^N X_i
$$
- 后续递归：
$$
X_{sm,t} = X_{sm,t-1} - \frac{X_{sm,t-1}}{N} + X_t
$$
> ATR 就是 $TR_{sm}$，同一套平滑公式

## 步骤4：+DI、-DI（方向指标，0~100）
$$
\begin{align*}
+DI_t &= 100 \cdot \frac{\(+DM\)_{sm,t}}{TR_{sm,t}} \\
-DI_t &= 100 \cdot \frac{-DM_{sm,t}}{TR_{sm,t}}
\end{align*}
$$

## 步骤5：DX（方向指数）
$$
DX_t = 100 \cdot \frac{|+DI_t - -DI_t|}{+DI_t + -DI_t}
$$
DX值域：0~100；DI两条线差距越大，DX越高

## 步骤6：ADX，对DX再做一遍Wilder平滑
$$
ADX_t = ADX_{t-1} - \frac{ADX_{t-1}}{N} + DX_t
$$
初始化：前N个DX取算术平均作为第一个ADX值

---
# ✅ ADX趋势过滤规则（CTA日内常用，适配你的期货）
> ADX本身不产生多空信号，只做**趋势状态过滤器**，搭配DualThrust、突破、均线系统使用
标准阈值（Wilder原版）：
- $ADX < 20$：震荡/无趋势 → **禁止开趋势单，过滤掉所有突破信号**
- $20 \le ADX < 25$：过渡区，趋势正在酝酿，谨慎
- $25 \le ADX < 40$：健康趋势，允许执行趋势策略
- $ADX > 40$：极强趋势，延续性好，但警惕超买衰竭，可降低仓位或收紧止盈
> 进阶加强过滤：`ADX>25 AND ADX > ADX[1]`（ADX同时向上抬升，趋势强度增强）

> 方向判断由DI负责：
> $+DI > -DI$ → 多头趋势；$-DI > +DI$ → 空头趋势

---
# Python极简伪代码（vnpy可以直接移植）
```python
def wilder_smooth(prev_smooth, new_val, n):
    return prev_smooth - prev_smooth / n + new_val

# 每根bar计算
plus_dm = max(h - h_prev, 0)
minus_dm = max(l_prev - l, 0)
if plus_dm > minus_dm:
    minus_dm = 0
else:
    plus_dm = 0

tr = max(h-l, abs(h-c_prev), abs(l-c_prev))

# 递归维护平滑值
sm_plus_dm = wilder_smooth(sm_plus_dm, plus_dm, 14)
sm_minus_dm = wilder_smooth(sm_minus_dm, minus_dm, 14)
sm_tr = wilder_smooth(sm_tr, tr, 14)

plus_di = 100 * sm_plus_dm / sm_tr
minus_di = 100 * sm_minus_dm / sm_tr

dx = 100 * abs(plus_di - minus_di) / (plus_di + minus_di)
adx = wilder_smooth(adx, dx, 14)

# 趋势过滤条件
trend_ok = adx > 25
long_ok = trend_ok and plus_di > minus_di
short_ok = trend_ok and minus_di > plus_di
```

---
# 坑点提醒（程序化高频踩坑）
1. ❌ 不要用EMA代替Wilder SMMA，结果和TA-Lib不一致，回测失真
2. ❌ 不要只看ADX，忽略DI；ADX高但DI反复交叉是震荡假突破
3. ❌ 不要把ADX当成反转指标；ADX冲高回落只代表趋势力度衰减，不等于马上反转
4. 国内生猪、纯碱这类品种日内波动大，可以测试N=10 / \(N=14\)，阈值微调至22~28

如果你需要，我可以给你一份**vnpy版完整ADX+DI指标类（继承Indicator）+ WFA滚动检验的过滤模块**，直接嵌入你的CTA策略。

> 本回答由AI生成，仅供参考，请仔细甄别，谨慎投资。