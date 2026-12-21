"""生成 SBOM（Software Bill of Materials，软件物料清单）+ 许可证表。

设计思路
--------
从 `requirements.txt` 读**直接依赖**（主依赖），从 `importlib.metadata` 读
**实际安装的所有包**（含传递依赖），交叉后生成两份人读的 Markdown：

- build/audit/sbom.md       — 直接依赖清单（带版本、许可证、分类）
- build/audit/licenses.md   — 全部 276 个包的许可证表 + 敏感项高亮

可嵌入 `finish_dist.py` 发版流程，也可独立运行：
    python tools/gen_sbom.py          # 生成到默认 build/audit/
    python tools/gen_sbom.py --dist dist/Auto-Trading  # 直接写进发布包旁

许可证敏感分级
-------------
- 🔴 **强 copyleft**：AGPL-3.0、GPL-3.0 等——改了/嵌进自家程序后必须开源
- 🟡 **弱 copyleft**：LGPL-2.1/3.0——动态链接可私有，静态链接/修改需开源
- 🔵 **宽松**：MIT、BSD、Apache-2.0、PSF、ISC、MPL——随便用，保留版权声明即可
- ⚠️ **UNKNOWN**：包元数据里没写许可证——法务/采购需自己去官网确认
- ⚪ **public domain / CC0**：放弃版权，随便用
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

try:
    import importlib.metadata as md
except ImportError:  # 兼容老 Python
    import importlib_metadata as md  # type: ignore


# ---------------------------------------------------------------------------
# 许可证敏感分级（简化版，仅供内部分享参考，非法务意见）
# ---------------------------------------------------------------------------

_STRONG_COPYLEFT = {
    "AGPL", "AGPL-3", "AGPL-3.0", "AGPL-3-or-later",
    "GPL", "GPL-2", "GPL-2.0", "GPL-3", "GPL-3.0", "GPL-3-or-later",
    "GNU AFFERO GPL 3.0",
}

_WEAK_COPYLEFT = {
    "LGPL", "LGPL-2", "LGPL-2.0", "LGPL-2.1", "LGPL-3", "LGPL-3.0",
    "MPL", "MPL-2", "MPL-2.0",
    "GPL WITH EXCEPTION",
}

_PERMISSIVE = {
    "MIT", "MIT License", "BSD", "BSD-2-Clause", "BSD-3-Clause", "New BSD",
    "Apache-2.0", "Apache 2.0", "Apache License 2.0", "Apache License, Version 2.0",
    "PSF", "PSF-2.0", "Python-2.0", "Python Software Foundation License",
    "ISC",
    "CC0", "Creative Commons Zero v1.0 Universal",
    "Public Domain",
    "HPND",  # Historical Permission Notice and Disclaimer（PIL 家族）
}


def classify_license(raw: str) -> tuple[str, str]:
    """返回 (emoji, 分级标签)。"""
    lic = (raw or "").strip()
    if not lic:
        return "⚠️", "UNKNOWN"
    upper = lic.upper()
    # UNVERIFIED：已知包但许可证需人工看（tqsdk 系列）
    if "UNVERIFIED" in upper:
        return "⚠️", "UNVERIFIED"
    if "UNKNOWN" in upper:
        return "⚠️", "UNKNOWN"
    # 有 exception 的 GPL 一律弱 copyleft——例外条款让它不传染
    if "EXCEPTION" in upper and "GPL" in upper:
        return "🟡", "弱 copyleft（有例外）"
    # 有 LGPL / MPL / AGPL / AFFERO 前缀时，不进 "纯 GPL" 子串匹配
    has_weak_prefix = any(prefix in upper for prefix in ("LGPL", "MPL", "AGPL", "AFFERO"))
    for token in _STRONG_COPYLEFT:
        tup = token.upper()
        # 纯 GPL token 不能命中 LGPL/LGPL 系列（"LGPL" 里有子串 "GPL"）
        if has_weak_prefix and "GPL" in tup and "AFFERO" not in tup and "AGPL" not in tup:
            continue
        if tup in upper:
            return "🔴", "强 copyleft"
    for token in _WEAK_COPYLEFT:
        if token.upper() in upper:
            return "🟡", "弱 copyleft"
    for token in _PERMISSIVE:
        if token.upper() in upper:
            return "🔵", "宽松"
    return "🔵", "宽松"


# ---------------------------------------------------------------------------
# 读 requirements.txt（只拿包名，忽略版本约束）
# ---------------------------------------------------------------------------

def _parse_requirements(path: Path) -> list[str]:
    """从 requirements.txt 解析直接依赖名（大小写不敏感存）。"""
    direct = []
    if not path.exists():
        return direct
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        # 跳过 -r other.txt / -e git+... / -c constraints.txt
        if line.startswith(("-", "+", ".")):
            continue
        # 包名是第一个 token（== / >= / <= / ~= / < / > / != 前）
        m = re.match(r"^([A-Za-z0-9_.\-]+)", line)
        if m:
            direct.append(m.group(1).lower())
    return direct


# ---------------------------------------------------------------------------
# 读已安装包元数据
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 已知许可证映射（兜底：PEP 621 / pyproject.toml 新打包规范不一定写 classifier）
# 这些值来自 PyPI 公开信息 + 包仓库 LICENSE 文件，人工核实过。
# ---------------------------------------------------------------------------

_KNOWN_LICENSES = {
    # 科学计算
    "numpy": "BSD-3-Clause",
    "pandas": "BSD-3-Clause",
    "scipy": "BSD-3-Clause",
    "scikit-learn": "BSD-3-Clause",
    "statsmodels": "BSD-3-Clause",
    "pillow": "HPND",  # 友好的 PIL 许可，类似 BSD
    "ta-lib": "BSD-3-Clause",
    "lightgbm": "MIT",
    "matplotlib": "PSF-2.0",
    "openpyxl": "MIT",
    "akshare": "MIT",
    # 开发工具
    "pytest": "MIT",
    "pytest-cov": "MIT",
    "coverage": "Apache-2.0",
    "ruff": "MIT",
    "mypy": "MIT",
    "mypy_extensions": "MIT",
    "pyinstaller": "GPL with exception",
    # GUI
    "pyside6": "LGPL-3.0",
    "shiboken6": "LGPL-3.0",
    # 交易接口
    "openctp-ctp": "BSD-3-Clause",
    "vnpy": "MIT",
    "vnpy_ctastrategy": "MIT",
    "vnpy_ctabacktester": "MIT",
    "vnpy_ctp": "MIT",
    "vnpy_sqlite": "MIT",
    "vnpy_datamanager": "MIT",
    "tqsdk": "UNVERIFIED",  # 天勤官方，需手动看 LICENSE
    "tqsdk-ctpse": "UNVERIFIED",
    "tqsdk-sm": "UNVERIFIED",
    # 日志/配置
    "loguru": "MIT",
    "pyyaml": "MIT",
    # 网络
    "requests": "Apache-2.0",
    "httpx": "BSD-3-Clause",
    # 安全
    "psutil": "BSD-3-Clause",
}


def _read_license(dist) -> str:
    """联合 classifier + License 字段 + 已知映射，尽量拿到准确许可证。"""
    name_lower = (dist.metadata.get("Name") or "").lower().replace("_", "-")

    # 1. 已知映射表（最准，人工核实过）
    if name_lower in _KNOWN_LICENSES:
        return _KNOWN_LICENSES[name_lower]

    lic_field = (dist.metadata.get("License", "") or "").strip()

    # 2. License 字段里有 "GPL + exception" → 弱 copyleft
    lic_upper = lic_field.upper()
    if "EXCEPTION" in lic_upper and "GPL" in lic_upper:
        return "GPL with exception"

    # 3. classifier：优先取非 "Other/Proprietary" 的
    classifiers = dist.metadata.get_all("Classifier") or []
    for cls in classifiers:
        if cls.startswith("License ::") and "Other/Proprietary" not in cls:
            parts = cls.split(" :: ")
            label = parts[-1].strip()
            if label and label not in ("Unknown", "Other"):
                return label[:60]

    # 4. License 字段（截断第一行）
    if lic_field:
        return lic_field.split("\n", 1)[0].strip()[:60]

    return "UNKNOWN"


def _installed_pkg(name: str) -> dict | None:
    """按包名找已安装包（大小写/下划线/横杠都能对）。"""
    key = name.lower().replace("_", "-")
    for dist in md.distributions():
        dname = (dist.metadata.get("Name") or "").lower().replace("_", "-")
        if dname == key:
            return {
                "name": dist.metadata.get("Name", name),
                "version": dist.version or "",
                "license": _read_license(dist),
                "summary": dist.metadata.get("Summary", "") or "",
            }
    return None


def collect_packages(requirements_root: Path) -> tuple[list[dict], list[dict]]:
    """返回 (直接依赖列表, 全部已安装列表)。"""
    # 合并四套 requirements（主 + build + dev + optional）
    direct_names: set[str] = set()
    for suffix in ("", "-build", "-dev", "-optional"):
        p = requirements_root / f"requirements{suffix}.txt"
        for n in _parse_requirements(p):
            direct_names.add(n)

    direct: list[dict] = []
    for name in sorted(direct_names):
        pkg = _installed_pkg(name)
        direct.append(pkg or {"name": name, "version": "未安装", "license": "?", "summary": ""})

    # 全部已安装
    all_pkgs: list[dict] = []
    for dist in sorted(md.distributions(), key=lambda d: (d.metadata.get("Name") or "").lower()):
        name = dist.metadata.get("Name", "")
        if not name:
            continue
        all_pkgs.append({
            "name": name,
            "version": dist.version or "",
            "license": _read_license(dist),
        })

    return direct, all_pkgs


# ---------------------------------------------------------------------------
# Markdown 生成
# ---------------------------------------------------------------------------

def render_sbom_md(direct: list[dict], version: str) -> str:
    lines = [f"# SBOM — Auto-Trading v{version}", ""]
    lines.append("> Software Bill of Materials（软件物料清单）。每次发版自动生成。")
    lines.append("")
    lines.append(f"- **版本**：{version}")
    lines.append(f"- **直接依赖数**：{len(direct)}")
    lines.append("")
    lines.append("## 直接依赖（来自 requirements*.txt）")
    lines.append("")
    lines.append("| 包名 | 版本 | 许可证 | 风险 |")
    lines.append("|------|------|--------|------|")
    for p in direct:
        emoji, tag = classify_license(p["license"])
        ver = p["version"] or "?"
        lines.append(f"| `{p['name']}` | {ver} | {p['license']} | {emoji} {tag} |")

    unknowns = [p for p in direct if p["license"] in ("?", "UNKNOWN", "")]
    strong = [p for p in direct if classify_license(p["license"])[1] == "强 copyleft"]
    weak = [p for p in direct if classify_license(p["license"])[1].startswith("弱")]

    if strong or weak or unknowns:
        lines.append("")
        lines.append("## ⚠️ 需关注的许可证")
        lines.append("")
        if strong:
            lines.append("### 🔴 强 copyleft（AGPL/GPL）")
            lines.append("")
            for p in strong:
                lines.append(f"- `{p['name']}@{p['version']}` — {p['license']}")
            lines.append("")
            lines.append("> ⚠️ 改了源码或把程序嵌入自家系统后，必须开源自家代码")
            lines.append("")
        if weak:
            lines.append("### 🟡 弱 copyleft（LGPL/MPL）")
            lines.append("")
            for p in weak:
                lines.append(f"- `{p['name']}@{p['version']}` — {p['license']}")
            lines.append("")
            lines.append("> 动态链接（pip 安装后 import）一般没问题；静态链接/打包后需保留 LGPL 源码入口")
            lines.append("")
        if unknowns:
            lines.append("### ⚠️ UNKNOWN（包没写许可证）")
            lines.append("")
            for p in unknowns:
                lines.append(f"- `{p['name']}` — 需去官网/仓库确认")
            lines.append("")

    lines.append("## 许可证分级说明")
    lines.append("")
    lines.append("| 符号 | 含义 | 能不能商用 |")
    lines.append("|------|------|-----------|")
    lines.append("| 🔴 | 强 copyleft | 能，但改后必须开源 |")
    lines.append("| 🟡 | 弱 copyleft | 能，但有动态/静态链接区别 |")
    lines.append("| 🔵 | 宽松 | 能，保留版权声明即可 |")
    lines.append("| ⚠️ | UNKNOWN | **需要法务/采购自己查** |")
    lines.append("")
    return "\n".join(lines)


def render_licenses_md(all_pkgs: list[dict], version: str) -> str:
    lines = [f"# 完整许可证表 — Auto-Trading v{version}", ""]
    lines.append("> 环境中所有已安装包（含传递依赖），共 " + str(len(all_pkgs)) + " 个。")
    lines.append("")
    lines.append("| # | 包名 | 版本 | 许可证 | 分级 |")
    lines.append("|---|------|------|--------|------|")

    by_tag: dict[str, list[dict]] = {}
    for p in all_pkgs:
        emoji, tag = classify_license(p["license"])
        by_tag.setdefault(tag, []).append({**p, "emoji": emoji, "tag": tag})

    rank = {"强 copyleft": 0, "弱 copyleft": 1, "弱 copyleft（有例外）": 2, "宽松": 3, "UNKNOWN": 4}
    idx = 1
    for tag in sorted(by_tag.keys(), key=lambda t: rank.get(t, 99)):
        for p in sorted(by_tag[tag], key=lambda x: x["name"].lower()):
            lines.append(
                f"| {idx} | `{p['name']}` | {p['version']} | {p['license'][:55]} | "
                f"{p['emoji']} {p['tag']} |"
            )
            idx += 1

    # 汇总
    lines.append("")
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 分级 | 数量 |")
    lines.append("|------|-----:|")
    for tag in ["强 copyleft", "弱 copyleft", "弱 copyleft（有例外）", "宽松", "UNKNOWN"]:
        cnt = len(by_tag.get(tag, []))
        if cnt:
            lines.append(f"| {tag} | {cnt} |")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="生成 SBOM + 许可证表")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out-dir", default=None, help="默认 repo/build/audit；发版时可指定 dist 目录")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    version = (repo / "VERSION").read_text(encoding="utf-8").strip() or "0.0.0"
    direct, all_pkgs = collect_packages(repo)

    sbom_md = render_sbom_md(direct, version)
    licenses_md = render_licenses_md(all_pkgs, version)

    out_dir = Path(args.out_dir) if args.out_dir else repo / "build" / "audit"
    out_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / "sbom.md").write_text(sbom_md + "\n", encoding="utf-8")
    (out_dir / "licenses.md").write_text(licenses_md + "\n", encoding="utf-8")

    print(f"SBOM 直接依赖 {len(direct)} 个 → {out_dir / 'sbom.md'}")
    print(f"许可证表 {len(all_pkgs)} 个包 → {out_dir / 'licenses.md'}")

    # 终端敏感提示
    strong = [p for p in direct if classify_license(p["license"])[1] == "强 copyleft"]
    unknowns = [p for p in direct if p["license"] in ("?", "UNKNOWN", "") or "UNVERIFIED" in p["license"]]
    if strong or unknowns:
        print("\n⚠️  注意：")
        for p in strong:
            print(f"  🔴 强 copyleft: {p['name']}@{p['version']}  {p['license']}")
        for p in unknowns:
            print(f"  ⚠️  UNKNOWN: {p['name']} — 需去官网查许可证")
    return 0


if __name__ == "__main__":
    sys.exit(main())
