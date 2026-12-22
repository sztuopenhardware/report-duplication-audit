---
name: report-duplication-audit
description: >-
  对课程或工程项目 Markdown 报告及其本地图片附件执行可复现的跨报告重复率判定（严格字面 13-gram + 改写参考 + MD5/感知哈希与强制多模态视觉复核）。
  当用户要求对多份报告做批量查重（batch）、或学生/小组自查报告重复率并获取合规整改清单与改后复检对比（self-check）时使用。
---

# 项目报告图文重复率判定（`report-duplication-audit`）

使用确定性 Python 脚本 + **强制多模态看图复核**，对多份 Markdown 报告与本地图片附件输出可复现、可核验、口吻客观的重复性判定报告。支持**教师全量批量查重（`batch`）**与**学生合规自查优化（`self-check`）**双模式。

## 硬性前提与能力门禁

1. **运行环境**：Python 3.9+，依赖仅 `pillow` 与 `numpy`（安装：`pip install pillow numpy`）。Windows PowerShell 运行时建议附加 `$env:PYTHONUTF8="1"; $env:PYTHONDONTWRITEBYTECODE="1"`。
2. **强制多模态看图门禁**：本 Skill **不设无看图降级模式**。执行 `--stage extract` 后，**你必须具备查看 PNG 图片（联系表）的能力**，逐对审核全部 `tier2`、`tier3` 与 `within` 候选对并填写 `decisions.json`。如果你当前不具备图片读取/视觉工具，**必须立即停止**并告知用户切换至支持多模态视觉的 AI Agent，**严禁跳过复核或伪造 `decisions.json`**。
3. **只读保护**：绝不修改任何原始报告与图片；所有中间 JSON 与联系表必须写入**输入目录之外**的 `--work-dir`。

## 学术诚信硬红线（`self-check` / 指导学生时必守）

详细分类见 [student_guidance.md](./references/student_guidance.md)。指导学生优化时：
- **严禁**代做同义词替换、语序打乱等机械洗稿以绕过查重；
- **严禁**建议学生通过裁边、调色、加滤镜、截图重存或 PNG↔JPG 转码伪装图片；
- **严禁**编造或篡改实验数据、波形与测试记录；
- **仅允许**基于合规工程导向指引学生整改：区分**【高优先级·必改/重测】**（独立撰写负责模块、补做本人实测工况与图件）与**【核实与补注来源】**（赛题官方图/小组共用平台注明来源与分工）。

## 执行步骤

完整算法阈值、误报判例与 `decisions.json` 字段规范见 [metrics_and_rules.md](./references/metrics_and_rules.md)。

### 1. 确认模式与目录
- **模式**：`batch`（全量评审，可选 `--export-student-dir` 导出脱敏个人反馈单）或 `self-check`（指定 `--target <编号或标识>`，可选 `--compare-with <首次summary.json>` 追踪改后降幅）。
- **输入目录**：`<input-dir>`（自动适配“每份报告一个子目录”或“同目录多份 `.md`”；自动识别 `images/`、`figs/`、`assets/` 等图片路径；默认排除 `*申请表*`；有 YAML 自动分同题同组/跨导师同名题/完全跨题，无 YAML 降级为全量两两比对）。
- **工作目录**：`<work-dir>`（使用临时目录或独立输出目录，避免污染报告源目录）。

### 2. 扫描生成清单
```powershell
python ./scripts/scan_manifest.py --input-dir "<input-dir>" --out "<work-dir>/manifest.json"
```
可选参数：`--exclude "<glob>"`、`--exclude-dirs "<dir1,dir2>"`、`--include-subdirs-only`。

### 3. 并行执行文本分析与图片初筛
```powershell
python ./scripts/analyze_text.py --manifest "<work-dir>/manifest.json" --out "<work-dir>/text_results.json"
python ./scripts/analyze_images.py --stage extract --manifest "<work-dir>/manifest.json" --work-dir "<work-dir>"
```
（可选参数：`--ngram 13`、`--paraphrase-threshold 0.65`。）

### 4. 强制多模态视觉复核
1. 检查 `<work-dir>/img_review/` 下生成的所有联系表：`tier2_sheet_*.png`、`tier3_sheet_*.png`、`within_sheet_*.png`。
2. **逐张打开查看**每一张联系表，按 [metrics_and_rules.md](./references/metrics_and_rules.md) 中的真/误报判例对 `<work-dir>/decisions_template.json` 中的**每一个** ID 填写终审结论，另存为 `<work-dir>/decisions.json`：
   - `tier2` / `tier3`：`confirmed_visual_dup` 或 `rejected_false_positive`（建议填写 `category` 与简明 `note`）
   - `within`：`confirmed_within_dup` 或 `sequential_distinct`
   - 若三类候选数均为 0，可直接将 `decisions_template.json` 传给下一步。

### 5. 回填复核结果并解锁图片统计
```powershell
python ./scripts/analyze_images.py --stage finalize --manifest "<work-dir>/manifest.json" --work-dir "<work-dir>" --decisions "<work-dir>/decisions.json" --out "<work-dir>/image_results.json"
```
> 若存在任意缺失或仍为 `PENDING` 的候选对，脚本会以退出码 `2` 拦截，补齐后再继续。

### 6. 渲染最终 Markdown 报告
- **教师批量模式（`batch`）**：
```powershell
python ./scripts/render_report.py --mode batch --manifest "<work-dir>/manifest.json" --text "<work-dir>/text_results.json" --images "<work-dir>/image_results.json" --out "<report.md>" --save-summary "<work-dir>/summary.json" --export-student-dir "<work-dir>/student_feedback"
```
- **学生自查模式（`self-check`）**：
```powershell
python ./scripts/render_report.py --mode self-check --target "<目标报告short_id或id>" --manifest "<work-dir>/manifest.json" --text "<work-dir>/text_results.json" --images "<work-dir>/image_results.json" --out "<self_check.md>" --save-summary "<work-dir>/summary_v1.json"
```
  改稿复检时追加：`--compare-with "<首次summary_v1.json>"`。
- 默认口径（可覆盖）：`--text-weight 0.70 --image-weight 0.30 --high 0.30 --mid 0.15 --single-high 0.40`。

### 7. 强制自检验收
```powershell
python ./scripts/verify_audit.py --mode <batch|self-check> --manifest "<work-dir>/manifest.json" --text "<work-dir>/text_results.json" --images "<work-dir>/image_results.json" --report "<report.md>"
```
确认退出码为 `0`（4/4 PASS）后，再向用户汇报最终报告链接、核心结论与关键核验发现。
