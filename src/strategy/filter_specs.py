"""开仓过滤器的注册表：一条闸门只在这里写一次。

功能：闸门的键、中文名、开关怎么判、参数（默认值 / 界面范围 / 对照档位）、
      归哪个引擎自己判，全部写在下面这张表里。
      出厂配置（empty_filters）、控制变量对照的 flt_* 清单、界面 FilterEditor
      都从它派生，不再各写一份。
原理：新增一条闸门只改这张表。哪个派生处漏了，tests/test_filter_specs.py
      会直接报出来，不靠人记得逐个文件补。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# 这些引擎的 evaluate 已经做了同名闸门。共享层跳过，改界面时写回原参数。
# 顺大逆小继承均线波段的 evaluate，同一套闸门也在引擎里跑，共享层同样要跳过。
EMA_FAMILY = ("ema_swing", "pullback_trend")


@dataclass(frozen=True)
class ParamSpec:
    """闸门里的一个参数：默认值、界面控件、对照档位都从这一条读。"""

    name: str
    default: Any
    label: str = ""  # 界面行标题；空=界面不显示
    kind: str = "int"  # int / float / bool / enum
    widget: str = ""  # 界面属性名；空=不建控件（界面上没有这一项）
    check_text: str = ""  # 开关的勾选文字
    note: str = ""  # 界面提示
    note_shared: str = ""  # 长度不给单独填时（均线波段）换成这句
    scope: str = "all"  # all / own（仅非均线波段）/ ema_swing
    ui_pos: int = 999  # 同一组里的行序，小的在上
    low: int = 2
    high: int = 10000
    decimals: int = 4
    choices: tuple[tuple[str, str], ...] = ()  # enum 的（显示文字, 取值）
    ofat_id: str = ""  # 空=不进控制变量对照
    ofat_label: str = ""
    ofat_levels: tuple[Any, ...] = ()
    ofat_note: str = ""
    ofat_arm: tuple[str, Any] | None = None  # 改数字时顺手写进闸门的（键, 值）
    arm_positive: bool = False  # 档位不大于 0 时不自动开闸（乖离上限）


@dataclass(frozen=True)
class EngineParam:
    """「引擎自己判」的闸门里，过滤器的一项对应引擎参数里的哪个键。

    filters_from_ema / sync_ema_params 都只读这张映射，不再各写一份。
    新增一条引擎自己判的闸门时，在 GateSpec 里补 engine_fields 就够了。
    """

    field: str  # filters 里的参数名
    key: str  # 引擎参数名
    kind: str = "num"  # num / int / flag / positive / enum / enum_flag
    default: Any = 0
    write: bool = True  # False=只读（长度跟信号发生器或方向选择器走）
    only_when_on: bool = False  # 只在闸门打开时才写（斜率均线）
    on_value: str = ""  # enum_flag：等于这个取值时写成 True（ADX 只支持 low）
    fallback_key: str = ""  # 原值是 0/空时改用这根（斜率均线跟止损均线）
    mirror: str = ""  # 额外写的镜像键，值=这条闸门是否算打开（use_bias_filter）


@dataclass(frozen=True)
class GateSpec:
    """一条闸门：开关怎么判、有哪些参数、界面与对照怎么分组。"""

    key: str
    title: str  # 界面分组标题
    section: str  # 控制变量对照里的分组
    stage: str  # 回测拦截层名（信号过滤·x）
    switch: str = "bool"  # bool / enum / positive
    switch_key: str = "enabled"
    switch_on: tuple[Any, ...] = (True,)
    mirror: str = ""  # 跟着数学值走的镜像键（bias.enabled）
    fields: tuple[ParamSpec, ...] = ()
    engine_fields: tuple[EngineParam, ...] = ()  # 引擎自己判的闸门：参数对应关系
    owned_by: tuple[str, ...] = ()  # 这些引擎自己判过，共享层跳过
    scan: bool = True  # 缺 K 线时算不算「开了闸门」
    flat: bool = False  # filters 里是标量（收盘前分钟）
    ui_order: int = 999


_EMA_OWNED = EMA_FAMILY

_GATES: tuple[GateSpec, ...] = (
    GateSpec(
        key="sar",
        title="SAR",
        section="SAR",
        stage="SAR",
        fields=(
            ParamSpec(
                "enabled",
                False,
                label="SAR确认",
                kind="bool",
                widget="sar_on",
                check_text="开仓要和 SAR 同向",
                note="翻向止损仍在出场逻辑里，和这个开关不是一回事",
                ui_pos=10,
                ofat_id="flt_sar_enabled",
                ofat_label="SAR确认",
                ofat_levels=(False, True),
                ofat_note="红点才做多，绿点才做空",
            ),
            ParamSpec("af_start", 0.02, kind="float"),
            ParamSpec(
                "af_step",
                0.02,
                label="SAR步长",
                kind="float",
                widget="sar_step",
                note="这套过滤器自己算 SAR，不读策略参数；出厂 0.02",
                scope="own",
                ui_pos=20,
                ofat_id="flt_sar_af_step",
                ofat_label="SAR加速步长",
                ofat_levels=(0.01, 0.02, 0.04),
                ofat_note="改数字时会打开 SAR 确认",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "af_max",
                0.2,
                label="SAR上限",
                kind="float",
                widget="sar_max",
                note="出厂 0.2",
                scope="own",
                ui_pos=30,
                ofat_id="flt_sar_af_max",
                ofat_label="SAR速度上限",
                ofat_levels=(0.1, 0.2, 0.3),
                ofat_note="改数字时会打开 SAR 确认",
                ofat_arm=("enabled", True),
            ),
        ),
        engine_fields=(
            EngineParam("enabled", "use_sar", kind="flag", default=True),
            # 加速因子仍归出场逻辑，这里只读不算改。
            EngineParam("af_start", "sar_af_start", default=0.02, write=False),
            EngineParam("af_step", "sar_af_step", default=0.02, write=False),
            EngineParam("af_max", "sar_af_max", default=0.2, write=False),
        ),
        owned_by=_EMA_OWNED,
        ui_order=10,
    ),
    GateSpec(
        key="bias",
        title="乖离",
        section="乖离",
        stage="乖离",
        # 乖离没有单独的勾选，上限大于 0 就是开。enabled 只是给旧逻辑读的镜像。
        switch="positive",
        switch_key="max_atr",
        mirror="enabled",
        fields=(
            ParamSpec(
                "enabled",
                False,
                kind="bool",
                ofat_id="flt_bias_enabled",
                ofat_label="乖离过滤",
                ofat_levels=(False, True),
                ofat_note="离止损太远不追",
            ),
            ParamSpec(
                "max_atr",
                0.0,
                label="乖离上限",
                kind="float",
                widget="bias_max",
                decimals=2,
                note="0=关闭。大于 0 时，收盘价离止损超过这个倍数就不开；报到柜台前价格又跑远了，也按这个倍数再看一次",
                ui_pos=10,
                ofat_id="flt_bias_max_atr",
                ofat_label="乖离上限×ATR",
                ofat_levels=(0.0, 2.5, 3.5, 5.0),
                ofat_note="大于 0 时会打开乖离过滤；0 表示不按距离拦",
                ofat_arm=("enabled", True),
                arm_positive=True,
            ),
            ParamSpec(
                "atr_period",
                20,
                label="乖离ATR根数",
                kind="int",
                widget="bias_period",
                note="出厂 20。均线波段里这也是止损 ATR 的根数",
                low=2,
                high=500,
                ui_pos=20,
                ofat_id="flt_bias_atr_period",
                ofat_label="乖离ATR根数",
                ofat_levels=(14, 20, 60),
                ofat_note="乖离上限填 0 时，这一档和基线一样",
            ),
        ),
        engine_fields=(
            # 乖离没有单独勾选：上限大于 0 就是开。
            EngineParam("enabled", "max_entry_bias_atr", kind="positive", default=2.5, write=False),
            EngineParam("max_atr", "max_entry_bias_atr", default=2.5, mirror="use_bias_filter"),
            EngineParam("atr_period", "bias_atr_period", kind="int", default=20),
        ),
        owned_by=_EMA_OWNED,
        ui_order=20,
    ),
    GateSpec(
        key="slope",
        title="斜率",
        section="斜率",
        stage="斜率",
        fields=(
            ParamSpec(
                "enabled",
                False,
                label="斜率门",
                kind="bool",
                widget="slope_on",
                check_text="均线太平或方向相反就不开",
                note="默认关",
                ui_pos=10,
                ofat_id="flt_slope_enabled",
                ofat_label="斜率门",
                ofat_levels=(False, True),
                ofat_note="均线太平或方向相反就不开",
            ),
            ParamSpec(
                "ema",
                60,
                label="斜率均线",
                kind="int",
                widget="slope_ema",
                note="过滤器自己的均线根数",
                ui_pos=20,
                ofat_id="flt_slope_ema",
                ofat_label="斜率均线根数",
                ofat_levels=(20, 60, 120),
                ofat_note="改数字时会打开斜率门",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "min_deg",
                3.0,
                label="最小倾角",
                kind="float",
                widget="slope_deg",
                decimals=2,
                note="单位度，出厂 3",
                ui_pos=30,
                ofat_id="flt_slope_min_deg",
                ofat_label="斜率最小倾角°",
                ofat_levels=(3.0, 5.0, 8.0),
                ofat_note="改数字时会打开斜率门",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "lookback",
                20,
                label="斜率回看",
                kind="int",
                widget="slope_look",
                note="出厂 20 根",
                low=2,
                high=500,
                ui_pos=40,
                ofat_id="flt_slope_lookback",
                ofat_label="斜率回看根数",
                ofat_levels=(10, 20, 40),
                ofat_note="改数字时会打开斜率门",
                ofat_arm=("enabled", True),
            ),
        ),
        engine_fields=(
            EngineParam("enabled", "use_slope_filter", kind="flag"),
            # 0=跟止损均线：勾上斜率门也不能把参考线换成另一根。
            EngineParam("ema", "slope_ema", kind="int", default=120, only_when_on=True, fallback_key="stop_ema"),
            EngineParam("min_deg", "slope_min_deg", default=3.0),
            EngineParam("lookback", "slope_lookback", kind="int", default=20),
        ),
        owned_by=_EMA_OWNED,
        ui_order=30,
    ),
    GateSpec(
        key="adx",
        title="ADX",
        section="ADX",
        stage="ADX",
        switch="enum",
        switch_key="mode",
        switch_on=("low", "high"),
        fields=(
            ParamSpec(
                "mode",
                "off",
                label="ADX",
                kind="enum",
                widget="adx_mode",
                choices=(
                    ("关", "off"),
                    ("太低不开（当没趋势）", "low"),
                    ("太高不开（当已经单边）", "high"),
                ),
                note="突破策略里原来的趋势过滤不要搬到这里再开一次，会拦两次",
                ui_pos=10,
                ofat_id="flt_adx_mode",
                ofat_label="ADX过滤",
                ofat_levels=("off", "low", "high"),
                ofat_note="off=不拦；low=低于阈值不开；high=高于阈值不开",
            ),
            ParamSpec(
                "period",
                14,
                label="ADX周期",
                kind="int",
                widget="adx_period",
                note="出厂 14",
                low=2,
                high=500,
                ui_pos=20,
                ofat_id="flt_adx_period",
                ofat_label="ADX周期",
                ofat_levels=(10, 14, 20),
                ofat_note="模式还关着时，改数字会改成低于阈值不开",
                ofat_arm=("mode", "low"),
            ),
            ParamSpec(
                "threshold",
                20.0,
                label="ADX门槛",
                kind="float",
                widget="adx_threshold",
                decimals=1,
                note="出厂 20",
                ui_pos=30,
                ofat_id="flt_adx_threshold",
                ofat_label="ADX阈值",
                ofat_levels=(20.0, 25.0, 30.0),
                ofat_note="模式还关着时，改数字会改成低于阈值不开",
                ofat_arm=("mode", "low"),
            ),
            # 慢跌放行只在均线波段的 ADX 拦截里生效。其它策略没有这条，面板上不显示。
            ParamSpec(
                "slow_release",
                False,
                label="慢跌放行",
                kind="bool",
                widget="slow_on",
                check_text="方向连续站稳就放行",
                scope="ema_swing",
                note="默认关。ADX 不到门槛时，方向和信号排列连续这么多根、并且 DI 同向，仍可开。急跌过了门槛不用等",
                ui_pos=40,
            ),
            ParamSpec(
                "slow_bars",
                8,
                label="连续根数",
                kind="int",
                widget="slow_bars",
                scope="ema_swing",
                note="出厂 8 根。15 分钟大约 2 小时。DI 用上面的 ADX 周期",
                low=2,
                high=40,
                ui_pos=50,
            ),
        ),
        engine_fields=(
            # 引擎只有「低于门槛不开」这一种，high 在引擎里等于关（和旧保存一致）。
            EngineParam("mode", "use_adx_filter", kind="enum_flag", on_value="low"),
            EngineParam("period", "adx_period", kind="int", default=14),
            EngineParam("threshold", "adx_flat", default=20.0),
            EngineParam("slow_release", "slow_trend_release", kind="flag"),
            EngineParam("slow_bars", "slow_trend_bars", kind="int", default=8),
        ),
        owned_by=_EMA_OWNED,
        ui_order=40,
    ),
    GateSpec(
        key="spread",
        title="均线缠绕",
        section="信号缠绕",
        stage="均线缠绕",
        fields=(
            ParamSpec(
                "enabled",
                False,
                label="短均线缠绕",
                kind="bool",
                widget="spread_on",
                check_text="短均线缠在一起就不开",
                note="三根线挤在一起才拦；线本身怎么排列仍是信号",
                ui_pos=10,
                ofat_id="flt_spread_enabled",
                ofat_label="短均线缠绕",
                ofat_levels=(False, True),
                ofat_note="三根短均线挤在一起就不开",
            ),
            ParamSpec(
                "a",
                5,
                label="短均线",
                kind="int",
                widget="spread_a",
                note="出厂 5 / 10 / 30，和信号均线互不覆盖",
                scope="own",
                ui_pos=30,
                ofat_id="flt_spread_a",
                ofat_label="缠绕均线A",
                ofat_levels=(5, 8, 10),
                ofat_note="改数字时会打开短均线缠绕",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "b",
                10,
                label="短均线",
                kind="int",
                widget="spread_b",
                note="出厂 5 / 10 / 30，和信号均线互不覆盖",
                scope="own",
                ui_pos=30,
                ofat_id="flt_spread_b",
                ofat_label="缠绕均线B",
                ofat_levels=(10, 20, 30),
                ofat_note="改数字时会打开短均线缠绕",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "c",
                30,
                label="短均线",
                kind="int",
                widget="spread_c",
                note="出厂 5 / 10 / 30，和信号均线互不覆盖",
                scope="own",
                ui_pos=30,
                ofat_id="flt_spread_c",
                ofat_label="缠绕均线C",
                ofat_levels=(20, 30, 60),
                ofat_note="改数字时会打开短均线缠绕",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "atr_mult",
                0.5,
                label="缠绕ATR倍数",
                kind="float",
                widget="spread_mult",
                decimals=2,
                note="小于这个倍数就当缠住，出厂 0.5",
                ui_pos=20,
                ofat_id="flt_spread_atr_mult",
                ofat_label="缠绕ATR倍数",
                ofat_levels=(0.3, 0.5, 0.8),
                ofat_note="改数字时会打开短均线缠绕",
                ofat_arm=("enabled", True),
            ),
        ),
        engine_fields=(
            EngineParam("enabled", "use_ema_spread_filter", kind="flag"),
            EngineParam("atr_mult", "ema_spread_atr_mult", default=0.5),
            # 短均线长度跟信号三线走，这里只读。
            EngineParam("a", "sig_ema_a", kind="int", default=5, write=False),
            EngineParam("b", "sig_ema_b", kind="int", default=10, write=False),
            EngineParam("c", "sig_ema_c", kind="int", default=30, write=False),
        ),
        owned_by=_EMA_OWNED,
        ui_order=50,
    ),
    GateSpec(
        key="divergence",
        title="三线发散",
        section="三线发散",
        stage="三线发散",
        fields=(
            ParamSpec(
                "enabled",
                False,
                label="三线发散",
                kind="bool",
                widget="divg_on",
                check_text="三线没继续发散就不开",
                note="根据信号均线是否发散拦截开仓信号",
                ui_pos=10,
                ofat_id="flt_divg_enabled",
                ofat_label="三线发散",
                ofat_levels=(False, True),
                ofat_note="三线没继续扩张就不开",
            ),
            ParamSpec(
                "a",
                5,
                label="发散均线",
                kind="int",
                widget="divg_a",
                note="出厂 5 / 10 / 30，和信号均线互不覆盖",
                scope="own",
                ui_pos=70,
                ofat_id="flt_divg_a",
                ofat_label="发散均线A",
                ofat_levels=(5, 8, 10),
                ofat_note="改数字时会打开三线发散",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "b",
                10,
                label="发散均线",
                kind="int",
                widget="divg_b",
                note="出厂 5 / 10 / 30，和信号均线互不覆盖",
                scope="own",
                ui_pos=70,
                ofat_id="flt_divg_b",
                ofat_label="发散均线B",
                ofat_levels=(10, 20, 30),
                ofat_note="改数字时会打开三线发散",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "c",
                30,
                label="发散均线",
                kind="int",
                widget="divg_c",
                note="出厂 5 / 10 / 30，和信号均线互不覆盖",
                scope="own",
                ui_pos=70,
                ofat_id="flt_divg_c",
                ofat_label="发散均线C",
                ofat_levels=(20, 30, 60),
                ofat_note="改数字时会打开三线发散",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "mode",
                "slope_segments",
                label="发散判据",
                kind="enum",
                widget="divg_mode",
                choices=(
                    ("整体宽度一阶差分（最宽松）", "delta"),
                    ("两段都要扩张", "segments"),
                    ("整体斜率+显著性", "slope"),
                    ("两段斜率+显著性（最严格）", "slope_segments"),
                ),
                note="整体宽度一阶差分最宽松，两段斜率+显著性最严格",
                ui_pos=20,
                ofat_id="flt_divg_mode",
                ofat_label="发散判据",
                ofat_levels=("delta", "segments", "slope", "slope_segments"),
                ofat_note="越往后越严；delta 只看本根与上一根",
            ),
            ParamSpec(
                "lookback",
                5,
                label="发散回看",
                kind="int",
                widget="divg_look",
                note="出厂 5 根，只管两种斜率口径",
                low=2,
                high=60,
                ui_pos=30,
                ofat_id="flt_divg_lookback",
                ofat_label="发散回看根数",
                ofat_levels=(3, 5, 10),
                ofat_note="改数字时会打开三线发散",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "min_slope",
                0.02,
                label="最小扩张斜率",
                kind="float",
                widget="divg_slope",
                note="ATR/根，出厂 0.02。填 0 取消这一条",
                ui_pos=40,
                ofat_id="flt_divg_min_slope",
                ofat_label="最小扩张斜率",
                ofat_levels=(0.0, 0.02, 0.05),
                ofat_note="ATR/根；只管两种斜率口径",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "min_t",
                1.5,
                label="斜率t下限",
                kind="float",
                widget="divg_t",
                decimals=2,
                note="出厂 1.5。填 0 取消这一条",
                ui_pos=50,
                ofat_id="flt_divg_min_t",
                ofat_label="斜率t下限",
                ofat_levels=(0.0, 1.5, 2.5),
                ofat_note="回归显著性的下限；填 0 取消这一条",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "min_r2",
                0.3,
                label="拟合R²下限",
                kind="float",
                widget="divg_r2",
                decimals=2,
                note="出厂 0.3。填 0 取消这一条",
                ui_pos=60,
                ofat_id="flt_divg_min_r2",
                ofat_label="拟合R²下限",
                ofat_levels=(0.0, 0.3, 0.6),
                ofat_note="拟合优度的下限；填 0 取消这一条",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "atr_period",
                20,
                label="发散ATR根数",
                kind="int",
                widget="divg_atr",
                note="出厂 20。宽度先除以它再比",
                low=2,
                high=500,
                ui_pos=80,
                ofat_id="flt_divg_atr_period",
                ofat_label="发散ATR根数",
                ofat_levels=(14, 20, 60),
                ofat_note="改数字时会打开三线发散",
                ofat_arm=("enabled", True),
            ),
        ),
        engine_fields=(
            EngineParam("enabled", "use_ema_divergence_filter", kind="flag"),
            EngineParam("mode", "divergence_mode", kind="enum", default="slope_segments"),
            EngineParam("lookback", "divergence_lookback", kind="int", default=5),
            EngineParam("min_slope", "divergence_min_slope", default=0.02),
            EngineParam("min_t", "divergence_min_t", default=1.5),
            EngineParam("min_r2", "divergence_min_r2", default=0.3),
            # 三线用引擎自己的信号三线、ATR 用乖离根数，这里只读不另存。
            EngineParam("a", "sig_ema_a", kind="int", default=5, write=False),
            EngineParam("b", "sig_ema_b", kind="int", default=10, write=False),
            EngineParam("c", "sig_ema_c", kind="int", default=30, write=False),
            EngineParam("atr_period", "bias_atr_period", kind="int", default=20, write=False),
        ),
        owned_by=_EMA_OWNED,
        ui_order=60,
    ),
    GateSpec(
        key="cross_age",
        title="离交叉根数",
        section="离交叉",
        stage="离交叉",
        # 只有均线波段/顺大逆小的 evaluate 会数「距信号三线交叉几根」，
        # 共享层没有这条判定；scan=False 表示不进共享层，也不进非该族的对照清单。
        switch="positive",
        switch_key="max_bars",
        scan=False,
        fields=(
            ParamSpec(
                "max_bars",
                0,
                label="离交叉最远根数",
                kind="int",
                widget="cross_age_max",
                scope="ema_family",
                low=0,
                high=500,
                note="距信号三线交叉的根数上限，交叉那根算 0；超过就不再追这一段，等下一次交叉。0=不限",
                ui_pos=10,
            ),
        ),
        engine_fields=(
            EngineParam("max_bars", "max_bars_from_cross", kind="int", default=0),
        ),
        owned_by=_EMA_OWNED,
        ui_order=65,
    ),
    GateSpec(
        key="dir_gap",
        title="均线缠绕",
        section="方向缠绕",
        stage="方向缠绕",
        fields=(
            ParamSpec(
                "enabled",
                False,
                label="长均线缠绕",
                kind="bool",
                widget="gap_on",
                check_text="长均线贴得太近就不开",
                note="出厂相差 0.1%",
                note_shared="出厂相差 0.1%。两根长度用方向选择器里的，这里只改相差多少",
                ui_pos=10,
                ofat_id="flt_dir_gap_enabled",
                ofat_label="长均线缠绕",
                ofat_levels=(False, True),
                ofat_note="两根长均线贴太近就不开",
            ),
            ParamSpec(
                "fast",
                60,
                label="长均线",
                kind="int",
                widget="gap_fast",
                note="出厂 60 / 120",
                scope="own",
                ui_pos=30,
                ofat_id="flt_dir_gap_fast",
                ofat_label="长均线快线",
                ofat_levels=(20, 60, 120),
                ofat_note="改数字时会打开长均线缠绕",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "slow",
                120,
                label="长均线",
                kind="int",
                widget="gap_slow",
                note="出厂 60 / 120",
                scope="own",
                ui_pos=30,
                ofat_id="flt_dir_gap_slow",
                ofat_label="长均线慢线",
                ofat_levels=(60, 120, 200),
                ofat_note="改数字时会打开长均线缠绕",
                ofat_arm=("enabled", True),
            ),
            ParamSpec(
                "min_pct",
                0.1,
                label="最小相差%",
                kind="float",
                widget="gap_pct",
                decimals=3,
                note="0 表示不拦",
                ui_pos=20,
                ofat_id="flt_dir_gap_min_pct",
                ofat_label="长均线最小相差%",
                ofat_levels=(0.05, 0.1, 0.2),
                ofat_note="改数字时会打开长均线缠绕",
                ofat_arm=("enabled", True),
            ),
        ),
        engine_fields=(
            EngineParam("enabled", "use_dir_gap_filter", kind="flag", default=True),
            # 长短均线长度跟方向选择器走，这里只读。
            EngineParam("fast", "dir_ema_fast", kind="int", default=60, write=False),
            EngineParam("slow", "dir_ema_slow", kind="int", default=120, write=False),
            EngineParam("min_pct", "dir_gap_min_pct", default=0.1),
        ),
        owned_by=_EMA_OWNED,
        ui_order=55,
    ),
    GateSpec(
        key="di",
        title="DI",
        section="DI",
        stage="DI",
        fields=(
            ParamSpec(
                "enabled",
                False,
                label="DI",
                kind="bool",
                widget="di_on",
                check_text="DI 方向要和开仓一致",
                note="默认关",
                ui_pos=10,
                ofat_id="flt_di_enabled",
                ofat_label="DI方向",
                ofat_levels=(False, True),
                ofat_note="DI 要和开仓方向一致",
            ),
            ParamSpec(
                "period",
                14,
                label="DI周期",
                kind="int",
                widget="di_period",
                note="出厂 14",
                low=2,
                high=500,
                ui_pos=20,
                ofat_id="flt_di_period",
                ofat_label="DI周期",
                ofat_levels=(10, 14, 20),
                ofat_note="改数字时会打开 DI",
                ofat_arm=("enabled", True),
            ),
        ),
        ui_order=70,
    ),
    GateSpec(
        key="volume",
        title="量能",
        section="量能",
        stage="量能",
        # 量能也没有单独的勾选，倍数大于 0 才看量。
        switch="positive",
        switch_key="mult",
        fields=(
            ParamSpec(
                "mult",
                0.0,
                label="量能倍数",
                kind="float",
                widget="vol_mult",
                decimals=2,
                note="0=不看量。大于 0 时，这根成交量低于均量×倍数就不开",
                ui_pos=10,
                ofat_id="flt_volume_mult",
                ofat_label="量能倍数",
                ofat_levels=(0.0, 0.8, 1.0, 1.2),
                ofat_note="0=不看量；大于 0 时成交量低于均量×倍数就不开",
            ),
            ParamSpec(
                "lookback",
                20,
                label="量能回看",
                kind="int",
                widget="vol_look",
                note="出厂 20 根",
                low=2,
                high=500,
                ui_pos=20,
                ofat_id="flt_volume_lookback",
                ofat_label="量能回看",
                ofat_levels=(10, 20, 40),
                ofat_note="倍数仍是 0 时，只改回看不会开始看量",
            ),
        ),
        ui_order=80,
    ),
    GateSpec(
        key="close_guard_min",
        title="收盘前",
        section="收盘",
        stage="收盘前停开",
        switch="positive",
        switch_key="close_guard_min",
        flat=True,
        # 收盘前停开有自己的一条路（看钟点，不看K线），缺K线时不算「开了闸门」。
        scan=False,
        fields=(
            ParamSpec(
                "close_guard_min",
                0,
                label="收盘前停开",
                kind="int",
                widget="close_guard",
                note="分钟。0=不拦。只挡新开仓，不平仓",
                low=0,
                high=240,
                ui_pos=10,
                ofat_id="flt_close_guard_min",
                ofat_label="收盘前停开分钟",
                ofat_levels=(0, 15, 30),
                ofat_note="0=不拦。只挡新开仓",
            ),
        ),
        engine_fields=(
            EngineParam("close_guard_min", "no_open_before_close_min", kind="int", default=30),
        ),
        owned_by=_EMA_OWNED,
        ui_order=90,
    ),
)


def gate_specs() -> tuple[GateSpec, ...]:
    """全部闸门，顺序就是出厂配置里的键序。"""
    return _GATES


def gates_by_key() -> dict[str, GateSpec]:
    """按 filters 里的键取闸门。"""
    return {gate.key: gate for gate in _GATES}


def empty_filters() -> dict[str, Any]:
    """出厂配置：全关。结构、默认值、键序都由注册表决定。"""
    out: dict[str, Any] = {}
    for gate in _GATES:
        if gate.flat:
            out[gate.key] = gate.fields[0].default
            continue
        out[gate.key] = {param.name: param.default for param in gate.fields}
    return out


def gate_is_on(gate: GateSpec, filters: dict[str, Any] | None) -> bool:
    """这条闸门在这一份 filters 里算不算打开。乖离、量能看数字，不看勾选。"""
    raw = (filters or {}).get(gate.key)
    if gate.flat:
        try:
            return float(raw or 0) > 0
        except (TypeError, ValueError):
            return False
    box = raw if isinstance(raw, dict) else {}
    if gate.switch == "bool":
        return bool(box.get(gate.switch_key))
    if gate.switch == "enum":
        return str(box.get(gate.switch_key) or "") in {str(item) for item in gate.switch_on}
    try:
        return float(box.get(gate.switch_key) or 0) > 0
    except (TypeError, ValueError):
        return False


def gate_owned(gate: GateSpec | str, engine: str) -> bool:
    """这个引擎的 evaluate 自己已经判过这条闸门，共享层不要再判一次。"""
    spec = gates_by_key().get(gate) if isinstance(gate, str) else gate
    return bool(spec and str(engine or "") in spec.owned_by)


@dataclass(frozen=True)
class FilterSwitchSpec:
    """per_symbol 过滤器覆盖表里的一列：引擎参数键、表头短名、出厂默认。"""

    key: str
    label: str
    default: bool


# 表头顺序与短名。新增开关优先在这里补一行；没补也会走下面的自动兜底。
FILTER_SWITCH_ORDER: tuple[str, ...] = (
    "use_sar",
    "use_bias_filter",
    "use_dir_filter",
    "use_sig_filter",
    "use_slope_filter",
    "use_adx_filter",
    "use_ema_spread_filter",
    "use_ema_divergence_filter",
    "use_dir_gap_filter",
)
FILTER_SWITCH_LABELS: dict[str, str] = {
    "use_sar": "SAR",
    "use_bias_filter": "乖离",
    "use_dir_filter": "方向",
    "use_sig_filter": "信号",
    "use_slope_filter": "斜率",
    "use_adx_filter": "ADX",
    "use_ema_spread_filter": "价差",
    "use_ema_divergence_filter": "三线发散",
    "use_dir_gap_filter": "方向缠绕",
    "use_market_filter": "行情过滤",
    "filter_enabled": "过滤开关",
}


def _gate_switch_labels() -> dict[str, str]:
    """从闸门注册表提取引擎开关键的中文标题，供没单独起短名的开关兜底。"""
    out: dict[str, str] = {}
    for gate in _GATES:
        for item in gate.engine_fields:
            if item.kind in ("flag", "enum_flag") and item.key.startswith("use_"):
                out.setdefault(item.key, gate.title)
            if item.mirror.startswith("use_"):
                out.setdefault(item.mirror, gate.title)
    return out


def filter_switch_specs(engine: str) -> list[FilterSwitchSpec]:
    """某引擎在 per_symbol 覆盖表里可调的过滤器开关。

    默认值从 params.section_defaults(engine) 读（唯一真源）；以后新增
    use_* 开关或带 flag 的闸门会自动出现，不用再改页面和 pipeline。
    """
    from src.strategy.params import section_defaults

    defaults = section_defaults(engine)
    if not defaults:
        return []
    gate_labels = _gate_switch_labels()
    keys: list[str] = []
    for key in FILTER_SWITCH_ORDER:
        if isinstance(defaults.get(key), bool):
            keys.append(key)
    # 引擎独有的 use_* 开关，以及以后新登记但没写进顺序表的开关
    for key, value in defaults.items():
        if key in keys or not isinstance(value, bool):
            continue
        if key.startswith("use_") or key == "filter_enabled":
            keys.append(key)
    specs: list[FilterSwitchSpec] = []
    for key in keys:
        label = FILTER_SWITCH_LABELS.get(key) or gate_labels.get(key) or key
        specs.append(
            FilterSwitchSpec(key=key, label=label, default=bool(defaults[key]))
        )
    return specs


def filter_switch_keys(engine: str) -> tuple[str, ...]:
    """某引擎可覆盖的过滤器开关键（按页面列顺序）。"""
    return tuple(spec.key for spec in filter_switch_specs(engine))


def filter_switch_defaults(engine: str) -> dict[str, bool]:
    """某引擎过滤器开关的出厂默认值，键与 filter_switch_keys 一致。"""
    return {spec.key: spec.default for spec in filter_switch_specs(engine)}


def resolve_engine_overrides(
    overrides: dict[str, Any] | None,
    engine: str,
) -> dict[str, Any]:
    """把 {section: {key: value}} 覆盖解析成指定引擎真正可用的参数字典。

    兼容旧数据里只写了 ema_swing 的过滤器组合：参数键在目标引擎存在就自动映射，
    不存在就丢弃，避免把别的引擎的参数写进 config。
    """
    from src.strategy.params import section_defaults

    box = overrides if isinstance(overrides, dict) else {}
    if not box:
        return {}
    direct = box.get(engine)
    if isinstance(direct, dict):
        return dict(direct)
    defaults = section_defaults(engine)
    if not defaults:
        return {}
    merged: dict[str, Any] = {}
    for params in box.values():
        if not isinstance(params, dict):
            continue
        for key, value in params.items():
            if key in defaults:
                merged[key] = value
    return merged
