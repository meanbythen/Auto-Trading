"""
风控页专用存档（只留 risk 段 + 单笔最大手数）。

功能：像交易配置页的「配置存档」一样，可存多份、覆盖、改名、一键应用、删除。
原理：写入 data/risk_presets.json；不碰策略腿、账户密码；应用时只盖住 risk，
      并可选恢复当时的单笔最大手数（写在 trade.ctp.max_order_volume）。
"""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

FILE_NAME = "risk_presets.json"
MAX_KEEP = 30


def presets_path(root: Path | str) -> Path:
    return Path(root) / "data" / FILE_NAME


def extract_risk_payload(cfg: dict[str, Any] | None) -> dict[str, Any]:
    """从整份配置抽出可存档的风控内容。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    risk = cfg.get("risk") if isinstance(cfg.get("risk"), dict) else {}
    payload: dict[str, Any] = {"risk": copy.deepcopy(risk)}
    # 风控页也管单笔最大手数，一并进存档
    trade = cfg.get("trade") if isinstance(cfg.get("trade"), dict) else {}
    ctp = trade.get("ctp") if isinstance(trade.get("ctp"), dict) else {}
    try:
        vol = int(ctp.get("max_order_volume") or 0)
    except (TypeError, ValueError):
        vol = 0
    if vol > 0:
        payload["max_order_volume"] = vol
    return payload


def preset_name(payload: dict[str, Any], when: datetime | None = None) -> str:
    """自动名：风控-单笔x%-热度y%-时间。"""
    now = when or datetime.now()
    risk = payload.get("risk") if isinstance(payload.get("risk"), dict) else {}
    port = risk.get("portfolio") if isinstance(risk.get("portfolio"), dict) else {}
    try:
        risk_pct = float(risk.get("risk_per_trade_pct") or 0)
    except (TypeError, ValueError):
        risk_pct = 0.0
    try:
        heat = float(port.get("max_heat_pct") or 0)
    except (TypeError, ValueError):
        heat = 0.0
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    return f"风控-单笔{risk_pct:g}%-热度{heat:g}%-{stamp}"


def load_presets(root: Path | str) -> list[dict[str, Any]]:
    path = presets_path(root)
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读取风控存档失败: {}", exc)
        return []
    if isinstance(raw, dict):
        items = raw.get("presets") or []
    elif isinstance(raw, list):
        items = raw
    else:
        return []
    return [item for item in items if isinstance(item, dict)]


def save_presets(root: Path | str, items: list[dict[str, Any]]) -> Path:
    path = presets_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"presets": items[:MAX_KEEP]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def add_preset(
    root: Path | str,
    cfg: dict[str, Any],
    when: datetime | None = None,
    *,
    name: str | None = None,
) -> dict[str, Any]:
    """把当前风控另存为一条新档。"""
    now = when or datetime.now()
    payload = extract_risk_payload(cfg)
    items = load_presets(root)
    taken = {str(item.get("name") or "") for item in items}
    label = (name or "").strip() or preset_name(payload, now)
    if label in taken:
        extra = 2
        candidate = f"{label}-{extra}"
        while candidate in taken:
            extra += 1
            candidate = f"{label}-{extra}"
        label = candidate
    vid = now.strftime("%Y%m%d_%H%M%S")
    taken_ids = {str(item.get("id") or "") for item in items}
    if vid in taken_ids:
        vid = f"{vid}_{now.strftime('%f')[:3]}"
    entry = {
        "id": vid,
        "name": label,
        "time": now.isoformat(timespec="seconds"),
        "payload": payload,
    }
    items.insert(0, entry)
    save_presets(root, items)
    logger.info("已保存风控存档 {}", label)
    return entry


def get_preset(root: Path | str, preset_id: str) -> dict[str, Any] | None:
    for item in load_presets(root):
        if str(item.get("id") or "") == str(preset_id):
            return item
    return None


def update_preset(root: Path | str, preset_id: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """用当前风控覆盖已有存档；id/名字保留。"""
    pid = str(preset_id or "").strip()
    if not pid:
        raise ValueError("请先选一份风控存档")
    items = load_presets(root)
    found: dict[str, Any] | None = None
    for item in items:
        if str(item.get("id") or "") == pid:
            found = item
            break
    if not found:
        raise ValueError("找不到这份风控存档")
    found["payload"] = extract_risk_payload(cfg)
    found["time"] = datetime.now().isoformat(timespec="seconds")
    save_presets(root, items)
    logger.info("已覆盖风控存档 {}", found.get("name"))
    return found


def delete_preset(root: Path | str, preset_id: str) -> str:
    """只删存档列表里的一份，不改正在用的 config.yaml。"""
    pid = str(preset_id or "").strip()
    if not pid:
        raise ValueError("请先选一份风控存档")
    items = load_presets(root)
    kept: list[dict[str, Any]] = []
    removed = ""
    for item in items:
        if str(item.get("id") or "") == pid and not removed:
            removed = str(item.get("name") or pid)
            continue
        kept.append(item)
    if not removed:
        raise ValueError("找不到这份风控存档")
    save_presets(root, kept)
    logger.info("已删除风控存档 {}", removed)
    return removed


def rename_preset(root: Path | str, preset_id: str, name: str) -> str:
    """改存档显示名；内容与 id 不动。"""
    pid = str(preset_id or "").strip()
    if not pid:
        raise ValueError("请先选一份风控存档")
    new_name = str(name or "").strip()
    if not new_name:
        raise ValueError("存档名称不能为空")
    items = load_presets(root)
    old_name = ""
    for item in items:
        if str(item.get("id") or "") == pid:
            old_name = str(item.get("name") or pid)
            break
    if not old_name:
        raise ValueError("找不到这份风控存档")
    if new_name != old_name and any(str(item.get("name") or "") == new_name for item in items):
        raise ValueError(f"已有一份同名存档：{new_name}")
    for item in items:
        if str(item.get("id") or "") == pid:
            item["name"] = new_name
    save_presets(root, items)
    logger.info("已重命名风控存档 {} -> {}", old_name, new_name)
    return new_name


def apply_payload_to_config(current: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """
    用存档盖住当前配置里的 risk（及可选单笔最大手数）。

    保留 contracts / capital 以外：存档里的 risk 整段替换；
    若存档缺 capital，则沿用当前本金，避免应用后本金变 0。
    """
    out = copy.deepcopy(current) if isinstance(current, dict) else {}
    body = payload if isinstance(payload, dict) else {}
    saved_risk = body.get("risk") if isinstance(body.get("risk"), dict) else {}
    merged_risk = copy.deepcopy(saved_risk)
    cur_risk = out.get("risk") if isinstance(out.get("risk"), dict) else {}
    # 合约乘数表、本金：存档没有或为空时保留当前
    if "contracts" not in merged_risk and isinstance(cur_risk.get("contracts"), dict):
        merged_risk["contracts"] = copy.deepcopy(cur_risk["contracts"])
    if not merged_risk.get("capital") and cur_risk.get("capital") is not None:
        merged_risk["capital"] = cur_risk.get("capital")
    out["risk"] = merged_risk
    vol = body.get("max_order_volume")
    try:
        volume = int(vol) if vol is not None else 0
    except (TypeError, ValueError):
        volume = 0
    if volume > 0:
        trade = out.setdefault("trade", {})
        if not isinstance(trade, dict):
            trade = {}
            out["trade"] = trade
        ctp = trade.get("ctp") if isinstance(trade.get("ctp"), dict) else {}
        ctp = dict(ctp)
        ctp["max_order_volume"] = max(1, min(1000, volume))
        trade["ctp"] = ctp
    return out


def summary_text(payload: dict[str, Any] | None) -> str:
    """应用前给人看一眼的摘要。"""
    body = payload if isinstance(payload, dict) else {}
    risk = body.get("risk") if isinstance(body.get("risk"), dict) else {}
    port = risk.get("portfolio") if isinstance(risk.get("portfolio"), dict) else {}
    kelly = risk.get("kelly") if isinstance(risk.get("kelly"), dict) else {}
    rows = [
        f"单笔风险：{risk.get('risk_per_trade_pct', '—')}%",
        f"保证金占用：{risk.get('margin_usage_pct', '—')}%",
        f"凯利：{'开' if kelly.get('enabled') else '关'}（上限 {kelly.get('max_f_pct', '—')}%）",
        f"热度：{port.get('max_heat_pct', '—')}% · 模式 {port.get('mode', '—')}",
    ]
    vol = body.get("max_order_volume")
    if vol:
        rows.append(f"单笔最大手数：{vol}")
    return "\n".join(rows)
