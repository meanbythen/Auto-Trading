"""
飞书长连接探针：不启交易界面，只验证「能不能收到私聊」。

用法（在项目根目录、已设 FEISHU_APP_SECRET）:
  .venv\\Scripts\\python.exe tools\\feishu_ws_probe.py

原理：用与交易程序相同的 app_id/密钥建一条 WS；你在飞书私聊机器人发任意字，
      这里应立刻打印。若连上了却永远无打印，问题在飞书后台权限/事件/发布，不在交易代码。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    from src.utils.config_assemble import load_runtime_config

    cfg = load_runtime_config()
    box = ((cfg or {}).get("runtime") or {}).get("remote_control") or {}
    app_id = str(box.get("app_id") or "").strip()
    env_name = str(box.get("app_secret_env") or "FEISHU_APP_SECRET").strip() or "FEISHU_APP_SECRET"
    secret = (os.environ.get(env_name) or "").strip() or str(box.get("app_secret") or "").strip()
    if not app_id or not secret:
        print(f"缺少 app_id 或密钥（环境变量 {env_name}）")
        return 1

    try:
        import lark_oapi as lark
    except ImportError:
        print("未安装 lark-oapi：pip install lark-oapi")
        return 1

    def on_message(data: object) -> None:
        print("—— 收到消息事件 ——")
        print(lark.JSON.marshal(data, indent=2))
        print("—— 结束 ——\n请把上面 JSON 里 sender.sender_id.open_id 抄进白名单。")

    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    cli = lark.ws.Client(app_id, secret, event_handler=handler, log_level=lark.LogLevel.INFO)
    print(f"探针启动 app_id={app_id[:12]}…")
    print("请先确认本机只有这一条长连接（先关掉交易程序），再在飞书私聊机器人发：遥控 状态")
    print("连上后若 30 秒内发消息仍无「收到消息事件」，去开放平台查：")
    print("  1) 机器人能力已开")
    print("  2) 权限含 im:message.p2p_msg:readonly 与 im:message:send_as_bot，且已发布")
    print("  3) 事件订阅=长连接，已添加「接收消息 im.message.receive_v1」，且已发布版本")
    print("Ctrl+C 退出\n")
    try:
        cli.start()
    except KeyboardInterrupt:
        print("已退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
