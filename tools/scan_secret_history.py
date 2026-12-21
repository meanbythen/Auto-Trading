"""密钥历史扫描：扫一遍 git log，看有没有把密码/密钥明文推上去过。

用法：python tools/scan_secret_history.py [--repo PATH] [--out PATH]

设计原则（按协作文档 06-下一步升级规划 #5）：
  - 只扫 git 历史，不读当前 config/ 目录（可能有明文密钥在你机器上）
  - 只出报告，不自动修复（git filter-repo 是破坏性操作，单独做）
  - 报告落盘 build/audit/secret_scan_report.md，留档
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path


# ---- 敏感关键词（正则） ----
# 只扫"明显是密钥/密码/令牌"的情况，避免误报正常业务字段
# 每条规则后面跟一个 _FalsePositiveHints，命中这些就当作伪阳性跳过
_FALSE_POSITIVE_HINTS = re.compile(
    r"(secret://|xxx|yyyy|\bplaceholder\b|密码放|密码是|password_env|不写进|gitignore|"
    r"^\s*#|docstring)",
    re.IGNORECASE,
)

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Personal Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36}\b")),
    ("钉钉 Bot Hook 含真实 access_token",
     re.compile(r"oapi\.dingtalk\.com/robot/send\?access_token=[A-Za-z0-9]{16,}")),
    ("飞书 Bot Hook 含真实 hook key",
     re.compile(r"open\.feishu\.cn/open-apis/bot/v2/hook/[A-Za-z0-9-]{24,}")),
    ("AWS Secret Access Key",
     re.compile(r"aws_secret_access_key\s*[:=]\s*['\"][A-Za-z0-9/+=]{20,}['\"]")),
    ("通用 API Key 字符串",
     re.compile(r"api[_-]?key\s*[:=]\s*['\"][A-Za-z0-9_\-.]{20,}['\"]", re.IGNORECASE)),
    ("GitHub OAuth App Client Secret",
     re.compile(r"ghp_[A-Za-z0-9]{36}\b")),
]

# ---- 敏感文件名模式 ----
# 只匹配"包含密钥明文的文件名"。config.example.yaml / rules/*.yaml / holidays.yaml 等公开配置不算
_SENSITIVE_FILE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^config\.ya?ml$"),              # 根目录
    re.compile(r"^config/config\.ya?ml$"),       # config/ 下
    re.compile(r"^secrets\.local\.ya?ml$"),
    re.compile(r"^secrets\..*\.json$"),
    re.compile(r"^config/secrets\..*"),
    re.compile(r"^config/accounts\.ya?ml$"),
    re.compile(r"^.*\.env(\..*)?$"),
    re.compile(r"^.*\.pem$"),
    re.compile(r"^.*\.(key|p12|pfx)$"),
    re.compile(r"^.*private_key.*$", re.IGNORECASE),
    re.compile(r"^.*credentials\.(ya?ml|json|env)$", re.IGNORECASE),
]


def _run(repo: Path, args: list[str]) -> str:
    out = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return (out.stdout or "") + (out.stderr or "")


def scan_gitignore(repo: Path) -> list[str]:
    """列出 .gitignore 里对敏感文件的覆盖情况。"""
    results: list[str] = []
    gitignore = repo / ".gitignore"
    if not gitignore.exists():
        results.append("⚠️ 没有 .gitignore — config.yaml 等敏感文件可能被意外提交")
        return results
    text = gitignore.read_text(encoding="utf-8", errors="replace")
    checks = [
        ("config.yaml / config/*.yaml", ["config.yaml", "config/*.yaml", "config/"]),
        ("secrets.local.yaml / secrets.*.json", ["secrets.local.yaml", "secrets.*.json"]),
        ("accounts.yaml", ["accounts.yaml", "config/accounts.yaml"]),
        ("data/ 目录（账本/实盘数据）", ["data/"]),
        ("logs/ 目录", ["logs/"]),
        (".env", [".env", ".env.*"]),
        ("*.pem / *.key", ["*.pem", "*.key"]),
    ]
    for label, patterns in checks:
        matched = [p for p in patterns if p in text]
        if matched:
            results.append(f"✅  .gitignore 覆盖 {label}（pattern: {matched}）")
        else:
            results.append(f"⚠️  .gitignore **没写** {label} — 建议加上")
    return results


def scan_sensitive_files(repo: Path) -> list[str]:
    """扫 git log，看历史上有没有提交过敏感文件名。"""
    out = _run(repo, ["log", "--all", "--name-only", "--pretty=format:"])
    ever_committed: set[str] = set()
    for line in out.splitlines():
        f = line.strip()
        if f:
            ever_committed.add(f)

    findings: list[str] = []
    for f in sorted(ever_committed):
        for pat in _SENSITIVE_FILE_PATTERNS:
            if pat.match(f):
                findings.append(f"⚠️  历史上提交过敏感文件: `{f}`")
                break
    if not findings:
        findings.append("✅  git 历史里**没有**出现过敏感文件名（config.yaml / secrets.* / .env / *.pem 等从未被追踪）")
    return findings


def scan_secret_patterns(repo: Path) -> list[str]:
    """扫 git log -p（所有 commit 的 diff），看有没有密钥字符串。"""
    out = _run(repo, ["log", "--all", "-p", "--no-color", "--ignore-all-space"])

    current_commit = ""
    file_hits: dict[str, set[str]] = {}
    for raw_line in out.splitlines():
        line = raw_line.rstrip()
        if line.startswith("commit "):
            current_commit = line.split()[1][:8]
        # 伪阳性排除：文档/注释/示例
        if _FALSE_POSITIVE_HINTS.search(line):
            continue
        for name, pat in _SECRET_PATTERNS:
            m = pat.search(line)
            if m:
                file_hits.setdefault(name, set()).add(
                    f"{current_commit}:{m.group(0)[:24]}..."
                )

    if not file_hits:
        return ["✅  git 历史 diff 里**没有**匹配到任何真实密钥正则（AWS/GitHub/飞书 hook key 等）。文档里的脱敏示例（xxx/secret://）不算命中。"]

    total = sum(len(v) for v in file_hits.values())
    findings = [f"⚠️  发现 {len(file_hits)} 类可疑模式，命中 {total} 处："]
    for name, hits in sorted(file_hits.items()):
        findings.append(f"  - **{name}**：{len(hits)} 处")
        for h in list(sorted(hits))[:5]:
            findings.append(f"    - {h}")
        if len(hits) > 5:
            findings.append(f"    - …还有 {len(hits) - 5} 处")
    findings.append("")
    findings.append("建议：用 `git log -p -S '<pattern>' --all` 定位具体内容，再评估要不要 git filter-repo 清理。")
    return findings


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".", help="git 仓库路径（默认当前）")
    ap.add_argument("--out", default="build/audit/secret_scan_report.md", help="报告输出路径")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    commits = _run(repo, ["log", "--all", "--oneline"])
    commit_count = len(commits.strip().splitlines()) if commits.strip() else 0

    ignore_results = scan_gitignore(repo)
    file_results = scan_sensitive_files(repo)
    pattern_results = scan_secret_patterns(repo)

    lines = [
        "# 密钥历史扫描报告",
        "",
        f"- 扫描日期：{__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 仓库：{repo}",
        f"- git commit 总数：**{commit_count}**",
        "",
        "## 一、.gitignore 覆盖情况",
        "",
    ]
    lines += ignore_results
    lines += ["", "## 二、敏感文件历史提交", ""]
    lines += file_results
    lines += ["", "## 三、diff 中的密钥正则匹配", ""]
    lines += pattern_results
    lines += ["", "## 结论", ""]

    all_ok = (
        not any("⚠️" in x for x in ignore_results)
        and not any("⚠️" in x for x in file_results)
        and not any("⚠️" in x for x in pattern_results)
    )
    if all_ok:
        lines.append("✅ **全部通过**：git 历史里没有发现明文提交密钥/密码/令牌。.gitignore 对敏感文件的覆盖也完整。")
    else:
        lines.append("⚠️  **有残留**：见上文。需要进一步排查的建议：")
        lines.append("")
        lines.append("1. 如果 file_results 有命中 → 用 `git log --follow -- <file>` 看具体是哪次提交的")
        lines.append("2. 如果 pattern_results 有命中 → 用 `git log -p -S '<pattern>' --all` 定位，然后评估要不要 git filter-repo 清理")
        lines.append("3. 如果 ignore_results 有警告 → 在 .gitignore 里补上对应 pattern")

    report = "\n".join(lines) + "\n"
    out.write_text(report, encoding="utf-8")

    # 终端摘要
    print(report)
    print(f"\n报告已落盘: {out}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
