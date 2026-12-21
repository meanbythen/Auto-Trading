"""CTP 多前置热备：拆地址、去重、登记顺序。"""


from src.trader.ctp_fronts import (
    collect_fronts,
    dump_front_field,
    format_fronts_ui,
    normalize_front,
    probe_front_list,
    register_fronts,
    split_fronts,
)
from src.trader.ctp_gateway import CtpSettings
from src.trader.ctp_profile import resolve_ctp_profile


def test_split_fronts_accepts_semicolon_and_list() -> None:
    """分号、逗号、YAML 列表都能收成同一份去重列表。"""
    text = "tcp://220.196.208.129:41206；tcp://220.196.208.130:41206, tcp://220.196.208.129:41206"
    listed = ["tcp://220.196.208.129:41206", "tcp://220.196.208.130:41206"]
    assert split_fronts(text) == listed
    assert split_fronts(listed) == listed
    assert dump_front_field(listed) == listed
    assert "208.130" in format_fronts_ui(text)


def test_collect_fronts_keeps_primary_first() -> None:
    """主地址在前，备用接在后面，重复的丢掉。"""
    assert collect_fronts(
        "tcp://a.com:1",
        ["tcp://b.com:1", "tcp://a.com:1"],
    ) == ["tcp://a.com:1", "tcp://b.com:1"]


def test_register_fronts_only_first() -> None:
    """openctp_ctp 6.7.11 Init 前多次 RegisterFront 会 C++ 层崩溃，
    所以只注册第一台确保 Init 不崩。"""

    class _Api:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def RegisterFront(self, front: str) -> None:
            self.seen.append(front)

    api = _Api()
    count = register_fronts(
        api,
        ["tcp://220.196.208.129:41206", "tcp://120.86.122.66:41206", ""],
    )
    # 只注册第一台
    assert count == 1
    assert len(api.seen) == 1
    assert api.seen[0].endswith("41206")
    assert "220.196.208.129" in api.seen[0]


def test_live_profile_yaml_list_becomes_settings_fronts() -> None:
    """真实档案写成列表后，通道设置里能看到多台备用。"""
    ctp = {
        "ctp_profile": "huatai_live",
        "ctp_profiles": {
            "huatai_live": {
                "kind": "live",
                "broker_id": "8080",
                "td_front": [
                    "tcp://220.196.208.129:41206",
                    "tcp://120.86.122.66:41206",
                ],
                "md_front": [
                    "tcp://220.196.208.129:41214",
                    "tcp://120.86.122.66:41214",
                ],
            }
        },
    }
    resolved = resolve_ctp_profile(ctp, account={"user_id": "20318052"})
    assert resolved["td_front"].endswith("41206")
    assert len(resolved["td_fronts"]) == 2
    settings = CtpSettings.from_cfg(
        {
            "trade": {"ctp": ctp},
            "account": {"user_id": "20318052"},
        }
    )
    assert len(settings.td_fronts) == 2
    assert settings.md_fronts[1].endswith("41214")


# ── normalize_front 边角 ──

def test_normalize_front_empty_returns_empty():
    assert normalize_front("") == ""
    assert normalize_front(None) == ""
    assert normalize_front("  ") == ""


def test_normalize_front_http_scheme_rewrites_to_tcp():
    assert normalize_front("http://host.com:1234") == "tcp://host.com:1234"
    assert normalize_front("udp://host.com:1234") == "udp://host.com:1234"  # 合法 scheme 保留


def test_normalize_front_host_only_padded_with_tcp():
    assert normalize_front("host.com:1234") == "tcp://host.com:1234"


# ── dump_front_field 边角 ──

def test_dump_front_field_empty_returns_empty_string():
    assert dump_front_field([]) == ""


def test_dump_front_field_single_returns_string():
    assert dump_front_field(["tcp://a.com:1"]) == "tcp://a.com:1"


# ── register_fronts 边角 ──

def test_register_fronts_no_method_returns_zero():
    count = register_fronts(object(), ["tcp://a.com:1"])
    assert count == 0


def test_register_fronts_all_empty_returns_zero():
    class _Api:
        def RegisterFront(self, front):
            raise AssertionError("should not be called")

    count = register_fronts(_Api(), ["", None, "   "])
    assert count == 0


def test_register_fronts_skips_empty_front():
    class _Api:
        def __init__(self):
            self.seen = []

        def RegisterFront(self, front):
            self.seen.append(front)

    api = _Api()
    count = register_fronts(api, ["", None, "  ", "tcp://a.com:1"])
    assert count == 1
    assert api.seen == ["tcp://a.com:1"]


# ── probe_front_list ──

def test_probe_front_list_calls_probe_tcp(monkeypatch):
    from src.trader import ctp_fronts

    def _fake(front, timeout_sec=3.0):
        return True if "a.com" in front else False

    monkeypatch.setattr(ctp_fronts, "probe_front_tcp", _fake)
    rows = probe_front_list(["tcp://a.com:1", "tcp://b.com:1"], timeout_sec=2.5)
    assert rows == [("tcp://a.com:1", True), ("tcp://b.com:1", False)]
