# 判定口径、阈值与视觉复核规范

## 1. 文本清洗与双口径指标

### 1.1 预处理规则（消除跨题 Markdown / LaTeX 噪音）
1. 剔除 YAML frontmatter（`^---\r?\n.*?\r?\n---\r?\n`）。
2. 剔除 `参考文献` 及其之后内容（`\n#+\s*参考文献[\s\S]*$`）。
   - *边界说明*：若个别报告在参考文献后还附有 `# 附录` / `# 心得体会`，会随该规则一并排除，报告第八章会自动记录受影响份数。
3. 使用兼容嵌套方括号的正则彻底移除图片链接（防止图注内含脚注 `^[1]^` 时渗漏路径）：
   `!\[(?:\\.|[^\[\]]|\[[^\]]*\])*\]\([^\)]*\)`
4. 移除表格对齐分隔线（`|---|---|`）、脚注标记（`^[n]^`）、URL、HTML 标签、纯 Markdown 排版符（`#`、`|`、`**`、`__`、`>`、列表符、围栏代码定界行；**保留代码块正文**）。
5. 保留公式数学内容，剔除纯 LaTeX 排版指令噪音（`$$`、`$`、`\text{`、`\mathrm{`、`\mathbf{`、`\boldsymbol{`、`\operatorname{`、`\left`、`\right`、`\displaystyle`、`\quad`、`\\`、`{`、`}`）。
6. ASCII 转小写，移除空白与纯标点，形成清洗字符流 `clean_chars` 及行号/章节映射。

### 1.2 指标 A：严格字面连续重复率（默认权重 **70%**）
- 跨报告连续 **≥ 13 个清洗字符**（`--ngram` 可调）命中即标记。
- 每篇报告使用**布尔并集掩码**去重统计（严禁把配对比例直接相加，避免多人同组重复计数）：
  `verbatim_ratio = sum(any_hit_mask) / len(clean_chars)`

### 1.3 指标 B：句/段级改写相似率（仅作参考列，权重 **0%**）
- 排除标题、代码块、表格行、独立公式与 `< 30` 清洗字或数字占比 `> 50%` 的行后切分分析单元。
- 使用 char 2-gram + 3-gram sublinear TF-IDF（`min_df=2`，L2 归一化）计算跨文档余弦相似度，默认阈值 **`0.65`**。
- 输出两项参考值：
  - `paraphrase_all_ratio`：`max_sim >= threshold` 的单元占全部单元字数比例；
  - `paraphrase_non_verbatim_ratio`：上述单元中内部字面命中率 `< 50%` 的子集占比（刻画纯改写/洗稿）。

## 2. 图片分层检测与强制视觉复核

### 2.1 指纹提取
对每张图做 EXIF 方向矫正并将透明通道合成至白底后计算：
- `MD5` 字节哈希
- `dHash`（64-bit，9×8 水平梯度）与 `vHash`（64-bit，8×9 垂直梯度）
- `pHash`（63-bit AC，32×32 2D DCT 左上 8×8 去 DC 按中位数二值化）
- `NCC`（64×64 零均值单位范数灰度余弦相似度）与 RGB 16-bin 颜色直方图余弦相似度

### 2.2 默认候选分级阈值
| 级别 | 触发条件 | 处理方式 |
| :--- | :--- | :--- |
| **Tier 1 (`exact_md5`)** | `md5 == md5` | 直接确认为精确重复 |
| **Tier 2 (`strong_visual`)** | `dHash <= 6 AND pHash <= 8 AND NCC >= 0.92` | 生成联系表，**强制看图确认** |
| **Tier 3 (`borderline_visual`)** | 非 T1/T2，满足 `dHash <= 12 OR pHash <= 12 OR NCC >= 0.85` | 生成联系表，**强制看图甄别真重复与误报** |
| **Within (`within_report`)** | 同报告内 `md5` 一致或 `dHash <= 8 OR pHash <= 8 OR NCC >= 0.90` | 生成联系表，**强制看图确认**（仅附注，不入总分） |

### 2.3 视觉复核判例指南
- **应判 `confirmed_visual_dup`（同源真重复）**：
  - PNG↔JPEG↔MPO 转码、重压缩、等比缩放（读数、波形交点、器件标号一致）；
  - 同一软件界面的不同裁剪范围屏幕实拍（如 VOFA+ 波形交点、缓冲区上限、刻度完全相同）；
  - 同一 EDA 原理图/PCB 的不同导出版本（布局、器件编号、标题栏日期或 5 位校准系数一致）。
- **应判 `rejected_false_positive`（误报剔除）**：
  - 同型号示波器/万用表/直流电源但**波形形状、数值或测试工况不同**；
  - 不同内容的白底框图/流程图/表格模板碰撞；
  - 同赛道底图但绘制了**不同任务路线示意图**；
  - 无关图表与实物照因留白或长宽比产生的低频哈希碰撞。
- **单篇内部 (`within`)**：
  - `confirmed_within_dup`：同一场景、同一读数、仅机位微调的冗余实拍或重复插图；
  - `sequential_distinct`：连续不同负载/工况测试图、PCB 顶底层、APP 启停不同界面状态。

### 2.4 `decisions.json` 格式
```json
{
  "tier2": {
    "T2-001": {
      "signature": "报告A::fig01.png||报告B::fig02.jpg",
      "verdict": "confirmed_visual_dup",
      "category": "",
      "note": "同源图 PNG→JPEG 转码，尺寸与读数一致"
    }
  },
  "tier3": {
    "T3-001": {
      "signature": "报告A::fig03.png||报告B::fig04.png",
      "verdict": "rejected_false_positive",
      "category": "同型号示波器不同工况波形",
      "note": "A 为空载纹波，B 为满载开关波形"
    }
  },
  "within": {
    "W-001": {
      "signature": "报告A::fig05.jpg||报告A::fig06.jpg",
      "verdict": "sequential_distinct",
      "category": "",
      "note": "连续不同负载电压读数"
    }
  }
}
```
注：`finalize` 同时支持按 `review_id` 或 `signature` 匹配。

## 3. 加权公式与分级阈值
$$\text{综合重复率} = 0.70 \times \text{严格字面重复率} + 0.30 \times \text{图片总重复率(MD5} \cup \text{视觉近似)}$$
- **高风险**：综合 ≥ 30.00%
- **中风险**：15.00% ≤ 综合 < 30.00%
- **低风险**：综合 < 15.00%
- **单维偏高预警**：综合 < 30.00%，但任一单维（字面或图片总重复率）≥ 40.00% 时标注 **`（单维偏高）`**。

## 4. 关系归类规则
- `同题同组`（`same_group`）：YAML `project-name` 规范化相同且 `instructor` 相同；
- `跨导师同名题`（`cross_instructor_same_topic`）：YAML `project-name` 相同但 `instructor` 不同；
- `完全跨题`（`cross_topic`）：YAML `project-name` 不同；
- `全量比对`（`unclassified`）：任一方缺少 YAML 课题元数据时的默认降级分类。
