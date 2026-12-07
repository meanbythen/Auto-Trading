"""
P0 验证：CTP 交易所原生止损单（条件单）是否被华泰柜台接受。

目的：
  当前 protective.py 里 CtpNativeStopAdapter 是占位（supported=False）。
  本脚本直接用 openctp_ctp 构造带 StopPrice + ContingentCondition 的条件单，
  看看华泰仿真柜台是接受还是报 `ERR_FIELD_NOT_FOUND` / `ERR_CONDITION_ORDER_NOT_SUPPORTED`。

运行方式：
  cd d:\\Auto-Trading
  python -m tools.test_ctp_stop_loss --symbol lh2611 --side long --stop 9100.0 --price 9098.0 --volume 1

脚本会依次：
  1. 从项目 config/config.yaml 加载 CTP 连接参数（自动补密钥）
  2. 连接 → 穿透认证 → 登录 → 结算单确认
  3. 发一张条件止损单（多单跌破 9100 平仓，止损触发后按对手价卖出）
  4. 等柜台回报 15 秒（委托回报 / 成交回报 / 错误回报）
  5. 条件单不触发就主动撤掉
  6. 断开并输出结论

注意：
  - 本脚本用 openctp_ctp 直接操作，不经过项目的 CtpGateway/CtpTrader 封装
  - 只在华泰仿真账号上跑，不要在真实资金账号发止损单
  - 需要先用 CTP 客户端在仿真账号手动开一笔多单，再用本脚本挂止损
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ── 让脚本能直接 python -m tools.test_ctp_stop_loss 运行 ──
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from loguru import logger  # noqa: E402

# CTP SPI 回调线程 → 主线程的事件通知
_front_connected = threading.Event()
_login_done = threading.Event()
_auth_done = threading.Event()
_confirm_done = threading.Event()
_order_sent = threading.Event()
_error = threading.Event()

_login_msg = ""
_error_msg = ""
_cond_order_ref = ""
_cond_front_id = 0
_cond_session_id = 0
_cond_order_sys_id = ""
_cond_status = ""
_cond_error = ""


def _symbol_exchange(symbol: str) -> tuple[str, str]:
    """合约 → (instrument_id, exchange_id)，大小写符合 CTP 约定。

    CZCE / CFFEX → 大写；SHFE / DCE / INE / GFEX → 小写。
    复用项目里 ctp_symbols 的逻辑，避免和正式链路对不上。
    """
    from src.trader.ctp_symbols import ctp_exchange_id, ctp_instrument_id

    exchange = ctp_exchange_id(symbol)
    instrument = ctp_instrument_id(symbol)
    return instrument, exchange


def _load_config(root: Path) -> dict[str, Any]:
    """从 config/config.yaml 加载，并注入 CTP 密钥。"""
    import yaml

    cfg_path = root / "config" / "config.yaml"
    if not cfg_path.exists():
        raise FileNotFoundError(f"找不到配置文件: {cfg_path}")
    raw = cfg_path.read_text(encoding="utf-8")
    cfg = yaml.safe_load(raw) or {}

    # 补密钥（密码、认证码在独立密钥文件里）
    try:
        from src.utils.config_loader import inject_ctp_secrets
        inject_ctp_secrets(cfg)
    except Exception as exc:
        logger.warning(f"补密钥失败: {exc}（密码/认证码可能为空）")

    return cfg


# ── CTP 字段辅助（openctp_ctp 的结构体必须先创建再赋值，不支持 keyword 构造） ──

def _do_auth(api, tdapi, s):
    f = tdapi.CThostFtdcReqAuthenticateField()
    f.BrokerID = s["broker_id"]
    f.UserID = s["user_id"]
    f.AppID = s["app_id"]
    f.AuthCode = s["auth_code"]
    api.ReqAuthenticate(f, 1)


def _do_login(api, tdapi, s):
    f = tdapi.CThostFtdcReqUserLoginField()
    f.BrokerID = s["broker_id"]
    f.UserID = s["user_id"]
    f.Password = s["password"]
    api.ReqUserLogin(f, 2)


def _do_confirm(api, tdapi, s):
    f = tdapi.CThostFtdcSettlementInfoConfirmField()
    f.BrokerID = s["broker_id"]
    f.InvestorID = s["user_id"]
    api.ReqSettlementInfoConfirm(f, 3)


def _rsp_ok(info) -> tuple[bool, str]:
    """柜台应答。ErrorID 为 0 或没有应答信息，都当作成功。"""
    if info is None:
        return True, ""
    error_id = int(getattr(info, "ErrorID", 0) or 0)
    message = str(getattr(info, "ErrorMsg", "") or "")
    if error_id == 0:
        return True, message
    return False, message or f"错误码 {error_id}"


def _extract_settings(cfg: dict[str, Any]) -> dict[str, str]:
    """
    从 cfg 里提取 CTP 连接参数字典。

    优先级：ctp_profiles.<chosen_profile> > trade.ctp.* > account.*。
    脚本独立运行，不经过 materialize，所以必须自己读 ctp_profiles 里的值。
    """
    trade = cfg.get("trade") or {}
    top_account = cfg.get("account") or {}
    ctp = trade.get("ctp") or {}
    profile_name = str(ctp.get("ctp_profile") or "").strip() or "huatai_sim"
    profiles = ctp.get("ctp_profiles") if isinstance(ctp, dict) else None
    profile_box = {}
    if isinstance(profiles, dict):
        # 先精确匹配 ctp_profile，找不到再 fallback 到第一个 kind=sim 的
        if profile_name and isinstance(profiles.get(profile_name), dict):
            profile_box = profiles[profile_name]
        else:
            for name, box in profiles.items():
                if isinstance(box, dict) and str(box.get("kind") or "").lower() == "sim":
                    profile_box = box
                    profile_name = name
                    break

    def _get(key: str, *fallbacks):
        """返回原始类型——str/int/float/list 都原样返回，不强制 str()。"""
        for src in (profile_box, ctp, top_account, trade):
            if isinstance(src, dict):
                v = src.get(key)
                if v is not None and v != "":
                    return v
        for fb in fallbacks:
            if fb is not None and fb != "":
                return fb
        return ""

    def _as_list(v) -> list[str]:
        """把 str 或 list 都统一成 list[str]。"""
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        if isinstance(v, str):
            text = v.strip()
            return [text] if text else []
        return []

    broker_id = str(_get("broker_id", "") or "").strip()
    user_id = str(_get("user_id", "") or "").strip()
    td_fronts_list = _as_list(_get("td_front", _get("td_fronts", [])))
    md_fronts_list = _as_list(_get("md_front", _get("md_fronts", [])))
    app_id = str(_get("app_id", "client_AutoTrading_1.0") or "").strip()
    auth_code = str(_get("auth_code") or "").strip()

    # 密码从密钥库读（密码不在 config 明文里）
    password = ""
    try:
        from src.utils.secret_store import default_store

        store = default_store()
        # 1. 账号自己的密码引用
        accounts = (cfg.get("config") or {}).get("accounts") or []
        # 2. profile 里的 password_ref
        ref = str(profile_box.get("password_ref") or "").strip()
        if ref:
            password = store.resolve(ref) or ""
        # 3. 环境变量
        if not password:
            env_name = str(profile_box.get("password_env") or "CTP_PASSWORD").strip()
            import os

            password = os.environ.get(env_name, "")
    except Exception as exc:  # noqa: BLE001
        logger.warning("读密码失败（可以手动在 CTP_PASSWORD 环境变量里设）: {}", exc)

    if not all([td_fronts_list, broker_id, user_id, app_id]):
        missing = []
        for label, val in [("td_front", td_fronts_list), ("broker_id", broker_id), ("user_id", user_id), ("app_id", app_id)]:
            if not val:
                missing.append(label)
        raise ValueError(
            f"配置缺少 CTP 连接参数: {missing}。\n"
            f"当前读取：profile={profile_name} broker={broker_id} user={user_id} front={td_fronts_list} app={app_id}"
        )

    logger.info(f"[CONFIG] 选的 profile: {profile_name}")
    return {
        "td_front": td_fronts_list,   # list[str]
        "md_front": md_fronts_list or td_fronts_list,
        "broker_id": broker_id,
        "user_id": user_id,
        "password": password,
        "app_id": app_id,
        "auth_code": auth_code,
    }


def main():
    parser = argparse.ArgumentParser(description="P0: 验证华泰仿真是否支持 CTP 原生条件止损单")
    parser.add_argument("--symbol", required=True, help="合约代码，如 lh2611、bu2612")
    parser.add_argument("--side", required=True, choices=["long", "short"], help="当前持有的方向（long=多，short=空）")
    parser.add_argument("--stop", type=float, required=True, help="止损触发价（触发条件）")
    parser.add_argument("--price", type=float, required=True, help="止损单挂单价（触发后按这个价报单；对手价更易成交）")
    parser.add_argument("--volume", type=int, default=1, help="止损平仓手数，默认 1")
    parser.add_argument("--timeout", type=float, default=30.0, help="等条件单回报的秒数，默认 30")
    parser.add_argument("--no-cancel", action="store_true", help="测试完不撤单（让你手动去柜台客户端看）")
    parser.add_argument("--profile", default="huatai_sim", help="用哪个 ctp_profiles 里的档案，默认 huatai_sim")
    args = parser.parse_args()

    # ── 加载配置 ──
    cfg = _load_config(_PROJECT_ROOT)
    # 允许命令行覆盖顶层 ctp_profile
    if args.profile:
        (cfg.setdefault("trade", {}).setdefault("ctp", {}))["ctp_profile"] = args.profile
    s = _extract_settings(cfg)
    logger.info(
        f"[CONFIG] broker={s['broker_id']} user={s['user_id']} "
        f"td_front={s['td_front']} app_id={s['app_id']}"
    )

    # ── import openctp_ctp ──
    try:
        from openctp_ctp import tdapi
    except ImportError:
        logger.error("openctp_ctp 未安装，请先 pip install openctp-ctp>=6.7.0")
        sys.exit(1)

    logger.info(f"[CTP] 接口版本: {tdapi.CThostFtdcTraderApi.GetApiVersion()}")

    # ── 字段枚举值（打印看看本后端暴露了哪些） ──
    logger.info(
        "[CTP] ContingentCondition 枚举: "
        f"Immediately=({tdapi.THOST_FTDC_CC_Immediately}), "
        f"LastPriceLesserEqualStopPrice=({tdapi.THOST_FTDC_CC_LastPriceLesserEqualStopPrice}), "
        f"LastPriceGreaterEqualStopPrice=({tdapi.THOST_FTDC_CC_LastPriceGreaterEqualStopPrice})"
    )

    # ── 真正继承 CTP 基类的 Spi（必须调基类 __init__，否则 OnFrontConnected 不会触发） ──
    class _TdSpi(tdapi.CThostFtdcTraderSpi):  # type: ignore
        def __init__(self):
            tdapi.CThostFtdcTraderSpi.__init__(self)

        # ── 连接 ──
        def OnFrontConnected(self):
            logger.info("[CTP] ✅ 交易前置已连接")
            _front_connected.set()

        def OnFrontDisconnected(self, reason: int):
            logger.error(f"[CTP] ❌ 前置断开 reason={reason}")
            _error_msg = f"OnFrontDisconnected reason={reason}"
            _error.set()

        def OnRspError(self, info, req, last):
            ok, msg = _rsp_ok(info)
            if not ok:
                logger.error(f"[CTP] ❌ 通用 rsp 错误 {msg}")
                _error_msg = f"OnRspError {msg}"
                _error.set()

        # ── 登录三步 ──
        def OnRspAuthenticate(self, field, info, req, last):
            ok, msg = _rsp_ok(info)
            if ok:
                logger.info("[CTP] ✅ 穿透式认证通过")
            else:
                logger.error(f"[CTP] ❌ 认证失败 {msg}")
                _error_msg = f"认证失败 {msg}"
                _error.set()
            _auth_done.set()

        def OnRspUserLogin(self, field, info, req, last):
            ok, msg = _rsp_ok(info)
            if ok:
                logger.info(f"[CTP] ✅ 登录成功 Front={field.FrontID} Session={field.SessionID}")
                global _td_front_id, _td_session_id
                _td_front_id = int(field.FrontID or 0)
                _td_session_id = int(field.SessionID or 0)
            else:
                logger.error(f"[CTP] ❌ 登录失败 {msg}")
                _error_msg = f"登录失败 {msg}"
                _error.set()
            _login_done.set()

        def OnRspSettlementInfoConfirm(self, field, info, req, last):
            ok, msg = _rsp_ok(info)
            if ok:
                logger.info("[CTP] ✅ 结算单已确认")
            else:
                logger.error(f"[CTP] ❌ 结算单确认失败 {msg}")
                _error_msg = f"结算单确认失败 {msg}"
                _error.set()
            _confirm_done.set()

        # ── 条件单/普通单回报 ──
        def OnRtnOrder(self, field):
            global _cond_order_ref, _cond_front_id, _cond_session_id, _cond_order_sys_id, _cond_status
            order_ref = str(field.OrderRef or "")
            logger.info(
                f"[CTP] 📋 OnRtnOrder ref={order_ref} status={field.OrderStatus} "
                f"front={field.FrontID} session={field.SessionID} sys={field.OrderSysID}"
            )
            if not _cond_order_ref:
                _cond_order_ref = order_ref
                _cond_front_id = int(field.FrontID or 0)
                _cond_session_id = int(field.SessionID or 0)
                _cond_order_sys_id = str(field.OrderSysID or "")
            _cond_status = str(field.OrderStatus or "")
            if field.OrderStatus in {"0", "1", "2", "3", "4", "5"}:
                _order_sent.set()

        def OnRtnTrade(self, field):
            logger.info(
                f"[CTP] 📊 OnRtnTrade ref={field.OrderRef} trade_id={field.TradeID} "
                f"price={field.Price} vol={field.Volume}"
            )
            _order_sent.set()

        def OnRspOrderInsert(self, field, info, req, last):
            ok, msg = _rsp_ok(info)
            if not ok:
                logger.error(
                    f"[CTP] ❌ OnRspOrderInsert ref={field.OrderRef} {msg} "
                    f"contingent={field.ContingentCondition} stop_price={field.StopPrice}"
                )
                _error_msg = f"OnRspOrderInsert {msg}"
                _error.set()
            else:
                logger.info(f"[CTP] ✅ OnRspOrderInsert ref={field.OrderRef} 柜台已受理条件单")

        def OnRspOrderAction(self, field, info, req, last):
            ok, msg = _rsp_ok(info)
            if ok:
                logger.info(f"[CTP] ✅ 撤单成功 ref={field.OrderRef}")
            else:
                logger.error(f"[CTP] ❌ 撤单失败 ref={field.OrderRef} {msg}")

        def OnRtnErrorConditionalOrder(self, field):
            """CTP 条件单的状态推送通道。

            名字里有 Error 但实际上是条件单状态回报通道——条件单报入柜台、
            条件触发、柜台撤条件单都会走这里，不是真的只推错误。
            正常状态 msg 可能是 "报单已提交" / "报单已触发" / "报单已撤销"。
            真正的错误（条件单字段被拒等）才需要设 _error。
            """
            ref = str(getattr(field, "OrderRef", "") or "")
            # 注意：这个结构体里的 OrderStatus 才是条件单状态码，不是 ErrCode
            cond_status = str(getattr(field, "OrderStatus", "") or "")
            msg = str(getattr(field, "StatusMsg", "") or "")
            logger.info(
                f"[CTP] 📌 OnRtnErrorConditionalOrder "
                f"OrderStatus={cond_status} msg={msg} ref={ref}"
            )
            # 只有明显是失败的状态才设 _error
            if cond_status in {"4", "5"} or "失败" in msg or "拒绝" in msg or "找不到" in msg:
                _error_msg = f"条件单异常 status={cond_status} msg={msg}"
                _error.set()

    spi = _TdSpi()
    # CreateFtdcTraderApi 只接受流文件目录一个参数
    flow_dir = Path("data/ctp_flow_stop_test") / s["user_id"]
    flow_dir.mkdir(parents=True, exist_ok=True)
    flow_str = str(flow_dir) + os.sep  # CTP 要求末尾有分隔符
    api = tdapi.CThostFtdcTraderApi.CreateFtdcTraderApi(flow_str)
    api.RegisterSpi(spi)
    api.SubscribePrivateTopic(tdapi.THOST_TERT_QUICK)
    api.SubscribePublicTopic(tdapi.THOST_TERT_QUICK)
    # 登记交易前置（openctp_ctp 6.7.11 在 Init 前多次 RegisterFront 会在
    # C++ 层崩 RuntimeError: Unknown channel，所以先只注册第一台）
    td_fronts = s["td_front"]
    if isinstance(td_fronts, str):
        td_fronts = [td_fronts]
    if td_fronts:
        only_front = str(td_fronts[0])
        logger.info(f"Init 前 RegisterFront 只调 1 次: {only_front}")
        api.RegisterFront(only_front)
    api.Init()
    # 等交易前置连上（CTP 是异步的，Init() 只是启动线程）
    if not _front_connected.wait(timeout=15) or _error.is_set():
        logger.error(f"❌ 交易前置连不上: {_error_msg or '超时'}")
        api.Release()
        sys.exit(1)

    # ── 连接 → 认证 → 登录 → 结算单确认 ──
    steps = [
        ("穿透式认证", lambda: _do_auth(api, tdapi, s), _auth_done),
        ("登录交易前置", lambda: _do_login(api, tdapi, s), _login_done),
        ("确认结算单", lambda: _do_confirm(api, tdapi, s), _confirm_done),
    ]
    for label, fn, ev in steps:
        logger.info(f"→ {label}")
        fn()
        if not ev.wait(timeout=20) or _error.is_set():
            logger.error(f"❌ {label} 超时或出错: {_error_msg}")
            api.Release()
            sys.exit(1)
        time.sleep(0.3)  # 柜台处理间隔

    # ── 构造条件止损单 ──
    instr, exch = _symbol_exchange(args.symbol)
    if args.side == "long":
        direction = tdapi.THOST_FTDC_D_Sell   # 多单止损 → 卖平
        # LastPrice ≤ StopPrice → 触发
        contingent = tdapi.THOST_FTDC_CC_LastPriceLesserEqualStopPrice
    else:
        direction = tdapi.THOST_FTDC_D_Buy    # 空单止损 → 买平
        # LastPrice ≥ StopPrice → 触发
        contingent = tdapi.THOST_FTDC_CC_LastPriceGreaterEqualStopPrice

    order_ref = f"STP{int(time.time() * 1000) % 1000000}"
    field = tdapi.CThostFtdcInputOrderField()
    field.BrokerID = s["broker_id"]
    field.InvestorID = s["user_id"]
    field.UserID = s["user_id"]
    field.InstrumentID = instr
    field.ExchangeID = exch
    field.OrderRef = order_ref
    field.Direction = direction
    field.CombOffsetFlag = tdapi.THOST_FTDC_OF_CloseToday  # 平仓（平今）
    # 注意：如果是昨仓平仓用 THOST_FTDC_OF_Close
    # 保守起见：如果不确定是今/昨，CloseToday 也能对部分昨仓生效，Close 则反之
    # 真实程序里会用 close_split 分拆；P0 测试直接 CloseToday 简单明了
    field.CombHedgeFlag = tdapi.THOST_FTDC_HF_Speculation
    field.OrderPriceType = tdapi.THOST_FTDC_OPT_LimitPrice  # 条件单触发后用限价
    field.LimitPrice = float(args.price)
    field.VolumeTotalOriginal = int(args.volume)
    field.TimeCondition = tdapi.THOST_FTDC_TC_GFD   # 今日有效
    field.VolumeCondition = tdapi.THOST_FTDC_VC_AV
    field.MinVolume = 1
    field.ForceCloseReason = tdapi.THOST_FTDC_FCC_NotForceClose
    field.UserForceClose = 0
    field.IsAutoSuspend = 0

    # ── 条件单核心字段 ──
    field.ContingentCondition = contingent          # 触发条件
    field.StopPrice = float(args.stop)              # 触发价

    logger.info(
        f"→ 发条件止损单 ref={order_ref}\n"
        f"   InstrumentID={field.InstrumentID} ExchangeID={field.ExchangeID}\n"
        f"   Direction={'Sell(卖平)' if direction == tdapi.THOST_FTDC_D_Sell else 'Buy(买平)'}\n"
        f"   CloseCloseFlag={field.CombOffsetFlag}\n"
        f"   触发条件 ContingentCondition={contingent} "
        f"({'LastPrice≤StopPrice' if args.side=='long' else 'LastPrice≥StopPrice'})\n"
        f"   StopPrice(触发价)={field.StopPrice} LimitPrice(挂单价)={field.LimitPrice}\n"
        f"   Volume={field.VolumeTotalOriginal}"
    )

    ret = int(api.ReqOrderInsert(field, 10) or 0)
    if ret != 0:
        logger.error(f"❌ ReqOrderInsert 返回码 {ret}（柜台根本没接收请求）")
        api.Release()
        sys.exit(2)

    # ── 等柜台回报 ──
    logger.info(f"⏳ 等待柜台回报（{args.timeout} 秒）...")
    for _ in range(int(args.timeout)):
        time.sleep(1)
        if _error.is_set():
            break
        if _order_sent.is_set() and _cond_status in {"0", "1", "2", "b", "c"}:
            # 已报入柜台 / 柜台已受理 / 部成 / 已成
            break

    # ── 输出结论 ──
    # CTP 条件单的状态码：0=已报 1=部成 2=已成 3=已撤 4=已拒 5=未知
    # 华泰仿真额外返回 b=已报入柜台, c=柜台已接受（条件未触发）
    print("\n" + "=" * 70)
    print("【P0 验证结论】")
    print("=" * 70)
    if _error.is_set():
        logger.error(
            f"❌ 柜台拒绝条件单！\n"
            f"   错误信息: {_error_msg}\n"
            f"   → 结论：华泰柜台不支持 CTP 原生条件止损单，\n"
            f"     或条件单里的某个字段被柜台拒绝。"
        )
        result = "BLOCKED"
    elif _cond_status in {"0", "1", "2", "b", "c"}:
        logger.info(
            f"✅ 柜台接受条件单！\n"
            f"   OrderRef={_cond_order_ref} FrontID={_cond_front_id} SessionID={_cond_session_id}\n"
            f"   OrderSysID={_cond_order_sys_id}\n"
            f"   OrderStatus={_cond_status} (0=已报 1=部成 2=已成 3=已撤 4=已拒 b=已报入 c=柜台已受理)\n"
            f"   → 结论：华泰柜台支持 CTP 原生条件止损单！"
        )
        result = "PASS"
    elif _cond_status == "3":
        logger.info("⚠️ 条件单已被撤单（可能是柜台自动清理，也可能触发后已成交）")
        result = "PASS_CANCELLED"
    else:
        logger.warning(
            f"⏳ 超时未收到回报，当前 status='{_cond_status}'\n"
            f"   可能还在柜台排队；你可以去柜台客户端查一下 ref={order_ref}"
        )
        result = "TIMEOUT"

    # ── 撤单（测试完别留一张在柜台） ──
    if not args.no_cancel and _cond_order_ref and result in {"PASS", "TIMEOUT"}:
        logger.info(f"→ 撤掉测试条件单 ref={_cond_order_ref}")
        cancel_field = tdapi.CThostFtdcInputOrderActionField()
        cancel_field.BrokerID = s["broker_id"]
        cancel_field.InvestorID = s["user_id"]
        cancel_field.UserID = s["user_id"]
        cancel_field.InstrumentID = instr
        cancel_field.ExchangeID = exch
        cancel_field.OrderRef = _cond_order_ref
        cancel_field.FrontID = _cond_front_id
        cancel_field.SessionID = _cond_session_id
        cancel_field.OrderSysID = _cond_order_sys_id
        cancel_field.ActionFlag = tdapi.THOST_FTDC_AF_Delete
        api.ReqOrderAction(cancel_field, 20)
        time.sleep(2)

    api.Release()
    print("\n" + "=" * 70)
    print(f"结果: {result}")
    print("=" * 70)
    sys.exit(0)


if __name__ == "__main__":
    main()
