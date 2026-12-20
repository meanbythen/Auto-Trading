# 03 门禁配置包：启用说明

本目录是**可直接拷贝进仓库**的配置，不是示意。启用顺序按 P0 → P1 来，别一次全开。

## 一、文件清单

| 文件 | 目标位置 | 作用 | 阶段 |
|---|---|---|---|
| `pre-commit-config.yaml` | `.pre-commit-config.yaml`（覆盖现有） | 提交前：ruff --fix、mypy、gitleaks、快速用例 | P0 |
| `ruff-security.toml` | 片段，合并进 `pyproject.toml` | 打开安全/缺陷类规则 | P0 |
| `bandit.yaml` | `bandit.yaml`（仓库根） | bandit 排除与跳过项 | P0 |
| `security.yml` | `.github/workflows/security.yml` | 密钥扫描 + SAST + 依赖漏洞 + SBOM | P0/P1 |
| `nightly.yml` | `.github/workflows/nightly.yml` | 夜间全量、perf/soak、SBOM 与许可证归档 | P1 |

## 二、新增开发依赖

追加到 `requirements-dev.txt`：

```text
bandit==1.8.0
semgrep==1.95.0
cyclonedx-bom==5.2.0
pip-licenses==5.0.0
diff-cover==9.2.0
radon==6.0.1
```

`gitleaks` 不通过 pip 装，用二进制（见下）。

## 三、启用步骤

### 1) gitleaks（密钥扫描，含历史）

Windows 本地：

```powershell
winget install gitleaks
# 或 scoop install gitleaks
```

历史扫描一次（首次会给出全部历史命中，逐条处理：轮换密钥或加入 `.gitleaksignore`）：

```powershell
gitleaks detect --source . --redact --verbose
```

只扫暂存区（进 pre-commit）：

```powershell
gitleaks protect --staged --redact
```

> 注意：本项目 `config/`、`logs/`、`data/` 里可能有账号信息，`.gitignore` 已覆盖但要确认它们**从未**被提交进历史。若有，按“轮换密码 > 清理历史”的顺序处理，别只做 `git rm`。

### 2) ruff 安全规则

把 `ruff-security.toml` 的 `[tool.ruff.lint]` 段替换进 `pyproject.toml`。**不要一次性全量清**，按下面节奏：

```powershell
# 第一批：只开 S（bandit 规则），先看有多少
python -m ruff check . --select S --statistics

# 只清高风险子集，其余进 per-file-ignores 挂账
python -m ruff check . --select S102,S301,S307,S506,S602,S605,S608
```

### 3) bandit

```powershell
python -m bandit -r src -c bandit.yaml -ll -f screen
# 通过标准：Medium/High 为 0
```

### 4) 新代码覆盖率（diff-cover）

在 `.github/workflows/tests.yml` 的 `Test gate` 之后加：

```yaml
      - name: Diff coverage (new lines >= 80%)
        run: |
          python -m coverage xml
          python -m diff_cover.diff_cover_tool coverage.xml --compare-branch=origin/main --fail-under=80
```

本地验证：

```powershell
python -m coverage run --branch -m pytest -q
python -m coverage xml
python -m diff_cover.diff_cover_tool coverage.xml --compare-branch=origin/main --fail-under=80
```

> 前两周先用 `--fail-under=0` 只出报告（观察误报），确认稳定后再改成 80 并加 `--fail-under`。

### 5) 安全流水线

把 `security.yml` 放到 `.github/workflows/`。首次跑完看三个结论文档：
- `gitleaks.sarif`：历史密钥命中
- `bandit.json` / `semgrep.sarif`：代码缺陷
- `sbom.json`：依赖清单（归档，随版本留存）

### 6) 夜间任务

`nightly.yml` 需要两个参数（在仓库 Settings → Secrets 里加，或先不启用通知）：

| Secret | 用途 | 必需 |
|---|---|---|
| `GITLEAKS_LICENSE` | 仅组织仓库需要；个人仓库免费可省略 | 否 |

夜间任务产出归档到 Actions Artifacts：`perf-report.json`、`soak-report.json`、`coverage-trend.json`、`sbom.json`、`licenses.json`。

## 四、许可证黑名单

在 `nightly.yml` 的许可证检查里，命中以下即失败（并按情况人工裁决）：

```text
GPL-2.0, GPL-3.0, AGPL-3.0, SSPL-1.0, BUSL-1.1, CC-BY-NC-*
# 允许（分发友好）：MIT, BSD-*, Apache-2.0, PSF-2.0, ISC, MPL-2.0, LGPL-*（动态链接且不修改）
```

项目是**本地自用工具**，分发范围小，风险主要在“将来对外发布 EXE”。只要不分发，GPL 依赖可接受；一旦分发给第三方，必须重审。

## 五、回退开关

任何一条新门禁若造成连续 2 天阻塞正常开发，按顺序处理：

1. 降级为 `continue-on-error: true`（只报警不阻断），并在 README 记一条待办
2. 缩小范围（例如只扫 `src/risk`、`src/trader`）
3. 最后才考虑关闭

**不要**因为“误报多”直接删掉门禁 —— 删掉的门禁不会再回来。
