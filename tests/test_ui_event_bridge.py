"""常驻 EventBus → 界面总线薄桥。"""

from __future__ import annotations

from src.kernel.events import EventBus


def test_attach_ui_event_bus_forwards_counter_update() -> None:
    # 不启完整 TradingBot：只测转发钩子形态。
    from src.scheduler.runner import TradingBot

    class _Stub:
        pass

    bot = _Stub()
    bot.events = EventBus()
    bot._ui_events = None
    bot._ui_bridge_handlers = []
    TradingBot.attach_ui_event_bus(bot, None)  # type: ignore[arg-type]

    ui = EventBus()
    seen: list[str] = []

    def _on(event) -> None:
        seen.append(str(event.name))

    ui.subscribe("counter_update", _on)
    TradingBot.attach_ui_event_bus(bot, ui)  # type: ignore[arg-type]
    bot.events.publish_safe("counter_update", {"source": "test"})
    assert seen == ["counter_update"]
    TradingBot.attach_ui_event_bus(bot, None)  # type: ignore[arg-type]
    seen.clear()
    bot.events.publish_safe("counter_update", {"source": "test"})
    assert seen == []
