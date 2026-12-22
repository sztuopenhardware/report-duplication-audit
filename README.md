<p align="center">
  <img src="./assets/readme/hero.svg" width="100%" alt="report-duplication-audit：课程与工程项目 Markdown 报告图文重复性判定 Agent Skill，采用 70% 严格字面 13-gram 并集与 30% 多模态联系表强制看图复核并集">
</p>

<p align="center">
  可复现的课程/工程报告<strong>图文重复性审计 Skill</strong>——消除口径偏差与示波器误报，仅依赖 <code>Pillow</code> + <code>NumPy</code>。
</p>

<p align="center">
  <a href="./SKILL.md">主工作流 SKILL.md</a> ·
  <a href="./references/metrics_and_rules.md">判定口径与判例</a> ·
  <a href="./references/student_guidance.md">学生合规优化指南</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="./LICENSE">MIT License</a>
</p>

---

## 为什么不只靠“提示词让 AI 查重”

- **硬字面口径零主观**：跨报告连续 **≥ 13 个清洗字符**命中即计入，采用布尔并集掩码去重（避免多人同组重复计字）；自动剥离 Markdown 表格线、路径与 LaTeX 排版噪音，并修复了图注含脚注（`![...^[1]^...](...)`）的路径渗漏问题。
- **改写参考不污染主排名**：独立的 char 2/3-gram TF-IDF（阈值 `0.65`）同时输出全部高相似占比与内部字面重叠 `< 50%` 的纯改写占比，仅作参考列。
- **强制多模态看图门禁**：自动提取 `MD5` + `dHash` / `vHash` / `pHash` / `NCC` 并生成并排联系表；调用方 AI **必须逐对审阅**全部 Tier 2 / Tier 3 / 单篇内部候选并写入 `decisions.json`，否则脚本以退出码 **`2`** 阻断出稿——既能捕获 PNG↔JPG 转码与跨导师同源原理图，又能拦截同型号示波器不同工况波形误报。
- **可核验的闭环输出**：内置 `verify_audit.py` 自动校验完整性、数学自洽（误差 ≤ 0.1pp）、零排版噪音与图片磁盘存在性。

<p align="center">
  <img src="./assets/readme/workflow.svg" width="100%" alt="五步确定性流水线：scan_manifest、analyze_text 与 analyze_images extract 并行、HARD GATE EXIT 2 多模态看图复核、render_report 与 verify_audit 4/4 PASS">
</p>

### 统一加权公式与风险分级

$$\text{综合重复率} = 70\% \times \text{严格字面重复率}(\ge 13\text{字}) + 30\% \times \text{图片总重复率}(\text{MD5} \cup \text{视觉复核})$$

| 等级 / 预警 | 判定条件 | 适用场景 |
| :--- | :--- | :--- |
| **高风险** | 综合重复率 ≥ `30.00%` | 重点人工核查原始工程与分工 |
| **中风险** | `15.00%` ≤ 综合重复率 < `30.00%` | 逐项核对重复段落与共享图源 |
| **低风险** | 综合重复率 < `15.00%` | 常规通过 |
| **单维偏高** | 综合 < `30.00%`，但字面或图片总重复率 ≥ `40.00%` | 防止单一维度高复用被加权稀释 |

> 所有阈值与权重均可通过命令行参数覆盖。无 YAML 课题元数据时自动降级为「全量两两比对」。

---

## 双模式与学术诚信红线

<p align="center">
  <img src="./assets/readme/modes.svg" width="100%" alt="双模式对照：教师 batch 全量批量查重与脱敏反馈单，学生 self-check 合规整改清单与 --compare-with 复检对比，以及严禁洗稿和伪装改图红线">
</p>

- **教师端（`batch`）**：输出完整排名表、按课题分组对照、重点配对文字/图片证据清单与单篇自重复附注；可选 `--export-student-dir` 为高/中风险与单维偏高报告生成**脱敏个人反馈单**（隐去他方真实姓名与正文）。
- **学生端（`self-check`）**：将命中项分为 **【高优先级·必改/重测】** 与 **【核实与补注来源】** 两类；改稿后附带 `--compare-with summary_v1.json` 自动生成前后降幅对比表（`Δ`）。
- **硬性前提**：本 Skill **不设无看图降级模式**。纯文本 AI 无法完成联系表复核，应提示用户切换至支持多模态视觉的 AI Agent。

---

## 快速开始

### 1. 安装依赖（Python 3.9+）

```bash
pip install -r requirements.txt
```

仅依赖 `pillow>=10.0.0` 与 `numpy>=1.24.0`，无需 `scipy`、`opencv` 或 `scikit-learn`。

### 2. 在任意支持的 AI 平台加载 Skill

| 平台 | 一键克隆命令 | 说明 |
| :--- | :--- | :--- |
| **Antigravity** | `git clone https://github.com/sztuopenhardware/report-duplication-audit.git .agents/skills/report-duplication-audit` | 打开工作区即可自动发现 |
| **Claude Code** | `git clone https://github.com/sztuopenhardware/report-duplication-audit.git .claude/skills/report-duplication-audit` | 遵循标准 `SKILL.md` 规范（也支持 `~/.claude/skills/`） |
| **OpenAI Codex** | `git clone https://github.com/sztuopenhardware/report-duplication-audit.git .agents/skills/report-duplication-audit` | 直接识别 `SKILL.md` |
| **Cursor** | `git clone https://github.com/sztuopenhardware/report-duplication-audit.git .cursor/skills/report-duplication-audit` | 可通过 `@SKILL.md` 触发执行 |

没有安装 `git` 时，可点击页面右上角 **Code → Download ZIP** 解压到上述目录。

### 3. 直接发给 AI 的提示词

**教师全量批量查重**
> 请使用 `report-duplication-audit` Skill，以 `batch` 模式检测 `输出报告/` 目录下的全部主报告与图片附件，中间产物放在临时目录，逐张完成联系表视觉复核后输出汇总报告，并为高/中风险及单维偏高学生导出脱敏个人反馈单。

**学生小组自查与优化清单**
> 请使用 `report-duplication-audit` Skill，以 `self-check` 模式对 `我的小组报告/` 目录进行自查（目标报告为 `张三`），完成视觉复核后输出合规整改清单并保存 `summary_v1.json`，不要帮我洗稿或改写他人文字。

**学生改稿后二次复检对比**
> 我已根据清单补充了独立测试波形并重写了负责模块，请再次以 `self-check` 模式检测 `我的小组报告_v2/`（目标 `张三`），附带 `--compare-with summary_v1.json` 展示改稿前后各项重复率变化。

---

<details>
<summary><b>展开查看目录结构与核心脚本说明</b></summary>

```text
report-duplication-audit/
├── SKILL.md                      # 主工作流与门禁约束
├── README.md                     # 仓库首页说明
├── requirements.txt              # pillow + numpy
├── LICENSE                       # MIT
├── assets/readme/                # 纯 SVG 首页视觉资产（hero / workflow / modes）
├── references/
│   ├── metrics_and_rules.md      # 数学口径、清洗规则、阈值与视觉判例
│   └── student_guidance.md       # 学生合规整改分类与红线指南
└── scripts/
    ├── scan_manifest.py          # 自适应发现报告与本地图片（兼容 images/figs/assets，可选 YAML）
    ├── analyze_text.py           # 严格 N-gram 字面并集 + char 2/3-gram TF-IDF 改写参考
    ├── analyze_images.py         # extract 指纹与联系表 / finalize 强制视觉复核回填门禁
    ├── render_report.py          # batch / self-check 报告、脱敏反馈单与复检对比渲染
    └── verify_audit.py           # 4 项完整性、数学自洽、零噪音与图片存在性校验
```

Windows PowerShell 运行脚本时建议附加：

```powershell
$env:PYTHONUTF8="1"; $env:PYTHONDONTWRITEBYTECODE="1"
```

</details>

## License

基于 [MIT License](./LICENSE) 开源。
