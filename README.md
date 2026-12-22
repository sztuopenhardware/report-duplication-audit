# `report-duplication-audit` 使用说明

本 Skill 用于对课程/工程项目 **Markdown 报告及本地图片附件**执行可复现、可追溯的重复性判定。只要在支持脚本执行与**多模态看图**的 AI Agent 中加载此目录，即可按完全一致的口径完成：

- **教师端（`batch`）**：全班/全库批量查重、综合排名与风险分级、证据摘录、可选导出脱敏个人反馈单。
- **学生端（`self-check`）**：小组内自查定位、区分“必改项”与“补注来源项”、改稿后复检对比降幅（`--compare-with`）。

## 1. 环境准备

```bash
pip install pillow numpy
```

要求 Python 3.9+（无 `scipy`、`opencv`、`scikit-learn` 等重型依赖）。

> **重要**：执行过程中必须由**支持看图的多模态 AI** 逐对审核联系表（`tier2/tier3/within`）；纯文本模型无法完成视觉复核门禁。

## 2. 在不同 AI 平台加载本 Skill

仓库地址：`https://github.com/sztuopenhardware/report-duplication-audit`

| 平台 | 一键克隆命令 | 说明 |
| :--- | :--- | :--- |
| **Antigravity** | `git clone https://github.com/sztuopenhardware/report-duplication-audit.git .agents/skills/report-duplication-audit` | 打开工作区即可自动发现 |
| **Claude Code** | `git clone https://github.com/sztuopenhardware/report-duplication-audit.git .claude/skills/report-duplication-audit` | 遵循标准 `SKILL.md` 发现规范（也可克隆到 `~/.claude/skills/`） |
| **OpenAI Codex** | `git clone https://github.com/sztuopenhardware/report-duplication-audit.git .agents/skills/report-duplication-audit` | 直接识别 `SKILL.md` |
| **Cursor** | `git clone https://github.com/sztuopenhardware/report-duplication-audit.git .cursor/skills/report-duplication-audit` | 可通过 `@SKILL.md` 触发执行 |

没有安装 `git` 时，也可在 GitHub 页面点击 **Code → Download ZIP** 解压至上述对应路径。

## 3. 典型调用提示词示例

### 教师全量批量查重
> 请使用 `report-duplication-audit` Skill，以 `batch` 模式检测 `输出报告/` 目录下的全部主报告与图片附件，将中间文件放到临时目录，完成全部联系表视觉复核后输出汇总报告，并为高/中风险及单维偏高学生导出脱敏个人反馈单。

### 学生小组自查与优化清单
> 请使用 `report-duplication-audit` Skill，以 `self-check` 模式对 `我的小组报告/` 目录进行自查（我的报告是 `张三`），完成视觉复核后输出合规整改清单与 `summary_v1.json`，不要帮我洗稿或改写他人的文字。

### 学生改稿后二次复检对比
> 我已根据清单补充了独立测试波形并重写了负责模块，请再次用 `report-duplication-audit` 的 `self-check` 模式检测 `我的小组报告_v2/`（目标 `张三`），并附带 `--compare-with summary_v1.json` 展示改稿前后各项重复率变化。

## 4. 目录结构

```text
report-duplication-audit/
├── SKILL.md                      # 主工作流与门禁约束
├── README.md                     # 跨平台使用说明（本文件）
├── references/
│   ├── metrics_and_rules.md      # 数学口径、清洗规则、阈值与视觉判例
│   └── student_guidance.md       # 学生合规整改分类与红线指南
└── scripts/
    ├── scan_manifest.py          # 自适应扫描报告与本地图片（可选 YAML）
    ├── analyze_text.py           # 字面 N-gram + TF-IDF 改写参考
    ├── analyze_images.py         # 指纹/联系表提取 + 强制视觉复核回填门禁
    ├── render_report.py          # batch / self-check 报告与脱敏反馈单渲染
    └── verify_audit.py           # 4 项完整性、数学与可追溯性自检
```
