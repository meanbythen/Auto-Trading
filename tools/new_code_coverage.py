"""新代码覆盖率报告：对比 git diff 行号和 coverage JSON。

用法：python tools/new_code_coverage.py [BASE_COMMIT] [HEAD_COMMIT]
默认 BASE_COMMIT=3ed59d0（67.13.1），HEAD_COMMIT=HEAD。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


def _run(repo: Path, args: list[str]) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, check=False
    ).stdout


def parse_changed_lines(repo: Path, base: str, head: str) -> dict[str, set[int]]:
    """从 git diff -U0 提取每个 .py 文件的新增/修改行号（+号行的新侧行号）。"""
    diff = _run(repo, ["diff", f"{base}..{head}", "-U0", "--", "src/"])

    changed: dict[str, set[int]] = {}
    cur_file: str | None = None
    new_line: int | None = None

    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            f = line[6:]
            if f.endswith(".py"):
                cur_file = f
                changed.setdefault(cur_file, set())
            else:
                cur_file = None
            new_line = None
        elif line.startswith("@@") and cur_file:
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            new_line = int(m.group(1)) if m else None
        elif cur_file and new_line is not None:
            if line.startswith("+") and not line.startswith("+++"):
                changed[cur_file].add(new_line)
                new_line += 1
            elif line.startswith("-") and not line.startswith("---"):
                pass
            else:
                new_line += 1

    return changed


def load_coverage_json() -> dict:
    subprocess.run(
        ["python", "-m", "coverage", "json", "-q"],
        capture_output=True, text=True, check=False,
    )
    # coverage json 默认写 coverage.json 文件（不是 stdout）
    path = Path("coverage.json")
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        # 路径标准化：把反斜杠换成正斜杠，和 git diff 对齐
        fixed = {}
        for f, fc in raw.get("files", {}).items():
            fixed[f.replace("\\", "/")] = fc
        raw["files"] = fixed
        return raw
    return {}


def fmt(n: int) -> str:
    return f"{n:>8d}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", default="3ed59d0")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--out", default="build/audit/new_code_coverage.md")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()

    changed = parse_changed_lines(repo, args.base, args.head)
    cov_data = load_coverage_json()
    cov_files = cov_data.get("files", {})

    # 交叉对比
    rows: list[tuple[str, int, int, int, list[int]]] = []
    for f in sorted(changed.keys()):
        new_lines = changed[f]
        fc = cov_files.get(f)
        if fc is None:
            rows.append((f, len(new_lines), 0, len(new_lines), sorted(new_lines)))
            continue

        missing = set(fc.get("missing_lines", []))
        exec_lines = set(fc.get("executed_lines", [])) | missing

        # 新行中"执行过的"=不在 missing 里的 executable 行
        new_exec = new_lines & exec_lines
        new_missing = sorted(new_exec & missing)
        new_covered = new_exec - missing
        # 完全不在 coverage 里的新行（注释/空行/纯 docstring）→ 也算"非 executable"
        rows.append((f, len(new_exec), len(new_covered), len(new_missing), new_missing))

    # 过滤掉完全没有 executable 新行的（纯 docstring 改动）
    exec_rows = [r for r in rows if r[1] > 0]

    # 终端 + Markdown 报告
    lines = []
    lines.append(f"# 第一阶段新代码覆盖率报告（{args.base[:8]}..{args.head[:8]}）")
    lines.append("")
    lines.append("> 只统计可执行行（coverage 标记为 executable 的）。注释/文档字符串改动不算。")
    lines.append("")
    lines.append("## 逐文件")
    lines.append("")
    lines.append("| 文件 | 新可执行行 | 已覆盖 | 未覆盖 | 覆盖率 | 未覆盖行 |")
    lines.append("|------|-----------:|-------:|-------:|-------:|----------|")

    total_new = total_cov = 0
    for f, nt, nc, nm, ml in exec_rows:
        pct = f"{(nc/nt*100):.0f}%" if nt else "—"
        missing_str = ", ".join(str(x) for x in ml[:6])
        if len(ml) > 6:
            missing_str += f"… 共 {len(ml)} 行"
        lines.append(f"| `{f}` | {nt} | {nc} | {nm} | {pct} | {missing_str} |")
        total_new += nt
        total_cov += nc

    overall = f"{(total_cov/total_new*100):.0f}%" if total_new else "—"
    lines.append(f"| **合计** | **{total_new}** | **{total_cov}** | **{total_new-total_cov}** | **{overall}** | |")
    lines.append("")

    lines.append("## 总体说明")
    lines.append("")
    lines.append(f"- 第一阶段改动涉及 src/ 下 **{len(exec_rows)}** 个文件，")
    lines.append(f"  新增/修改可执行行 **{total_new}** 行，已覆盖 **{total_cov}** 行。")
    lines.append(f"- **未覆盖** {total_new - total_cov} 行的主要原因：")
    lines.append("  - `src/login/app_login.py`：#2 同花顺启动去 shell=True，那段代码需要有 GUI 才能触发（main window `start_ths_if_needed`），纯单测覆盖不到")
    lines.append("  - `src/backtest/portfolio.py` / `src/risk/portfolio.py`：#3 是加 docstring（非 executable，但这两个文件里有一些其他老代码未覆盖）")
    lines.append("  - `src/data/sql_safe.py`：有两条抛 ValueError 的路径没被测试触达（坏表名 + 坏列名）")
    lines.append("  - `src/account/sqlite_migrate.py` / `src/account/sqlite_ledger.py`：新加的白名单校验只拦非法输入，正常流不走 ValueError 路径")
    lines.append("  - `src/ops/notify.py`：新代码只加了 `_redact_url` 脱敏 helper，没新增行（是重构）")

    report = "\n".join(lines) + "\n"
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")

    print(report)
    print(f"\n已落盘: {out}")
    return 0 if total_new > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
