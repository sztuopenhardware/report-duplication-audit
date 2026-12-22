#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Render Markdown duplication audit reports in two modes:
- batch      : Full-corpus teacher audit report + optional anonymized per-student feedback cards
- self-check : Actionable, integrity-compliant student self-check & optimization checklist
               (supports --compare-with <prev_summary.json> for before/after delta tracking)

HARD GATE: Refuses to run (exit code 2) unless image_results.json has visual_review_verified == true.
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

REL_CN = {
    "same_group": "同题同组",
    "cross_instructor_same_topic": "跨导师同名题",
    "cross_topic": "完全跨题",
    "unclassified": "全量比对",
    "同题同组": "同题同组",
    "跨导师同名题": "跨导师同名题",
    "完全跨题": "完全跨题",
    "全量比对": "全量比对",
}

ATTRIBUTION_KEYWORDS = ("官方", "赛题", "公共", "任务书", "模板", "赛道", "题目", "共用框图")


def pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def pp_delta(new_v: float, old_v: float) -> str:
    d = (new_v - old_v) * 100.0
    sign = "+" if d > 0 else ""
    return f"{sign}{d:.2f} pp"


def esc_cell(s) -> str:
    if s is None:
        return ""
    s = str(s).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    s = s.replace("|", "\\|")
    return re.sub(r"\s+", " ", s).strip()


def trunc(s: str, max_len: int = 180) -> str:
    s = esc_cell(s)
    return s if len(s) <= max_len else s[:max_len] + "……"


def pkey(a: int, b: int) -> Tuple[int, int]:
    return (min(a, b), max(a, b))


def fmt_match_type(mt: str, tier: str) -> str:
    if mt == "exact_md5":
        return "MD5精确一致"
    if tier == "tier2_strong_visual":
        return "视觉近似(强匹配)"
    return "视觉近似(边界复核)"


def classify_img_action(note: str, rel_type: str, cap: str) -> str:
    combined = f"{note} {cap}"
    if any(k in combined for k in ATTRIBUTION_KEYWORDS) or rel_type == "cross_instructor_same_topic":
        return "【核实与补注来源】"
    return "【高优先级·必改/重测】"


def verify_visual_gate(ir: dict) -> None:
    cfg = ir.get("config", {})
    if cfg.get("visual_review_verified") is not True:
        print(
            "ERROR: Mandatory visual review gate FAILED. image_results.json does not have "
            "'visual_review_verified': true. Complete visual review via analyze_images.py --stage finalize first.",
            file=sys.stderr,
        )
        sys.exit(2)
    rc = cfg.get("review_counts", {})
    for prefix in ("tier2", "tier3", "within"):
        rev = rc.get(f"{prefix}_reviewed", -1)
        conf = rc.get(f"{prefix}_confirmed", -2)
        rej = rc.get(f"{prefix}_rejected", -2)
        if rev != conf + rej:
            print(f"ERROR: Inconsistent visual review counts for {prefix}: reviewed={rev} != {conf}+{rej}", file=sys.stderr)
            sys.exit(2)


def compute_rows(mf: dict, tr: dict, ir: dict, w_t: float, w_i: float, high_th: float, mid_th: float, sh_th: float) -> List[dict]:
    rows = []
    for r in mf["reports"]:
        rid = r["id"]
        k = str(rid)
        t = tr["per_report"][k]
        im = ir["per_report"][k]

        v = float(t["verbatim_ratio"])
        p_all = float(t["paraphrase_all_ratio"])
        p_nv = float(t["paraphrase_non_verbatim_ratio"])
        im_e = float(im["image_exact_ratio"])
        im_t = float(im["image_total_ratio"])
        w = w_t * v + w_i * im_t

        if w >= high_th:
            tier = "高风险"
        elif w >= mid_th:
            tier = "中风险"
        else:
            tier = "低风险"

        single_high = (w < high_th) and (v >= sh_th or im_t >= sh_th)
        tier_display = f"{tier}（单维偏高）" if single_high else tier

        src_parts = []
        if t["top_text_sources"]:
            ts = t["top_text_sources"][0]
            if ts["verbatim_ratio"] >= 0.01:
                src_parts.append(f"文:{ts['short_id']}({REL_CN.get(ts['relation_type'], ts['relation_type'])},{pct(ts['verbatim_ratio'])})")
        if im["top_image_sources"]:
            isrc = im["top_image_sources"][0]
            src_parts.append(f"图:{isrc['peer_short']}({REL_CN.get(isrc['relation_type'], isrc['relation_type'])},{isrc['dup_images']}/{im['total_images']})")
        main_src = "；".join(src_parts) if src_parts else "无显著单一来源"

        rows.append({
            "id": rid,
            "short_id": r["short_id"],
            "student_name": r.get("student_name", ""),
            "course_name": r.get("course_name", ""),
            "instructor": r.get("instructor", ""),
            "project_name": r.get("project_name", ""),
            "norm_project": r.get("norm_project", ""),
            "has_metadata": r.get("has_metadata", False),
            "total_clean_chars": t["total_clean_chars"],
            "verbatim_chars": t["verbatim_chars"],
            "verbatim_ratio": v,
            "paraphrase_all_ratio": p_all,
            "paraphrase_non_verbatim_ratio": p_nv,
            "total_images": im["total_images"],
            "exact_dup_images": im["exact_dup_images"],
            "visual_dup_only_images": im["visual_dup_only_images"],
            "total_dup_images": im["total_dup_images"],
            "image_exact_ratio": im_e,
            "image_total_ratio": im_t,
            "within_report_dups": im.get("within_report_dups", []),
            "weighted_ratio": w,
            "tier": tier,
            "single_high": single_high,
            "tier_display": tier_display,
            "main_src": main_src,
        })

    rows.sort(key=lambda x: (-x["weighted_ratio"], -x["verbatim_ratio"], -x["image_total_ratio"], x["id"]))
    for idx, row in enumerate(rows, 1):
        row["rank"] = idx
    return rows


def render_batch(mf, tr, ir, rows, args) -> str:
    row_by_id = {x["id"]: x for x in rows}
    text_pairs = {pkey(p["id_a"], p["id_b"]): p for p in tr["pairs"]}
    img_pairs = {pkey(p["id_a"], p["id_b"]): p for p in ir["pairs"]}

    n_rep = len(rows)
    n_high = sum(1 for x in rows if x["tier"] == "高风险")
    n_mid = sum(1 for x in rows if x["tier"] == "中风险")
    n_low = sum(1 for x in rows if x["tier"] == "低风险")
    single_high_rows = [x for x in rows if x["single_high"]]
    total_clean = sum(x["total_clean_chars"] for x in rows)
    total_verb = sum(x["verbatim_chars"] for x in rows)
    total_imgs = sum(x["total_images"] for x in rows)
    total_exact_imgs = sum(x["exact_dup_images"] for x in rows)
    total_vis_imgs = sum(x["visual_dup_only_images"] for x in rows)
    total_dup_imgs = sum(x["total_dup_images"] for x in rows)

    sv = sorted(x["verbatim_ratio"] for x in rows)
    sw = sorted(x["weighted_ratio"] for x in rows)
    icfg = ir["config"]
    rc = icfg["review_counts"]
    tnotes = tr["calibration_notes"]
    t_ngram = tr["config"]["verbatim_n"]
    p_th = tr["config"]["paraphrase_threshold"]
    wt_pct = int(round(args.text_weight * 100))
    wi_pct = int(round(args.image_weight * 100))

    lines: List[str] = []
    add = lines.append

    add(f"# {n_rep}份项目工作报告重复性判定报告")
    add("")
    add(f"> 检测范围：`{mf['base_dir']}` 下 **{n_rep}** 份主报告 `.md` 与 **{total_imgs}** 张本地图片附件（{total_clean:,} 清洗字符、{n_rep * (n_rep - 1) // 2} 组全量两两配对）。")
    add(f"> 排除规则：{', '.join(mf.get('exclude_files', []))}；所有原始报告与图片均保持只读未改动。")
    add("")

    # Section 1
    add("## 一、检测范围与判定口径说明")
    add("")
    add("| 维度 | 指标名称 | 定义与参数 | 是否计入综合率 |")
    add("| :--- | :--- | :--- | :--- |")
    add(f"| **文本（主）** | 严格字面连续重复率 | 跨报告连续 **≥ {t_ngram} 个清洗字符**命中即计入；布尔并集掩码去重 | **是（权重 {wt_pct}%）** |")
    add(f"| **文本（参考）** | 句/段级改写相似率 | char 2/3-gram sublinear TF-IDF（阈值 **{p_th}**）；展示全部高相似占比 / 纯改写占比（内部字面重叠 <50%） | 否（仅作参考列） |")
    add("| **图片（主）** | 跨报告图片总重复率 | `MD5 精确一致` ∪ 经多模态人工视觉复核确认的 `视觉近似`（去重并集） | **是（权重 {0}%）** |".format(wi_pct))
    add("| **图片（附注）** | 单篇内部自重复 | 同报告内高度一致/冗余实拍图片对 | 否（单独附注） |")
    add("")
    add(f"$$\\text{{综合重复率}} = {wt_pct}\\% \\times \\text{{严格字面重复率}} + {wi_pct}\\% \\times \\text{{图片总重复率(MD5}} \\cup \\text{{视觉近似)}}$$")
    add("")
    add(f"- **风险分级**：高风险 ≥ {pct(args.high)} ｜ 中风险 {pct(args.mid)} ～ < {pct(args.high)} ｜ 低风险 < {pct(args.mid)}；综合未达高风险但单维 ≥ {pct(args.single_high)} 标注 **`（单维偏高）`**。")
    add("")

    # Section 2
    add("## 二、总体结论与风险分布概览")
    add("")
    add("| 风险等级 | 份数 | 占比 | 报告名单（综合重复率） |")
    add("| :--- | :---: | :---: | :--- |")
    high_list = "、".join(f"`{x['short_id']}`({pct(x['weighted_ratio'])})" for x in rows if x["tier"] == "高风险") or "无"
    mid_list = "、".join(f"`{x['short_id']}`({pct(x['weighted_ratio'])})" for x in rows if x["tier"] == "中风险") or "无"
    low_rows = [x for x in rows if x["tier"] == "低风险"]
    low_list = (
        f"共 {n_low} 份（{pct(min(x['weighted_ratio'] for x in low_rows))} ～ {pct(max(x['weighted_ratio'] for x in low_rows))}）"
        if low_rows else "无"
    )
    add(f"| **高风险（≥ {pct(args.high)}）** | {n_high} | {pct(n_high/n_rep)} | {high_list} |")
    add(f"| **中风险（{pct(args.mid)} ～ < {pct(args.high)}）** | {n_mid} | {pct(n_mid/n_rep)} | {mid_list} |")
    add(f"| **低风险（< {pct(args.mid)}）** | {n_low} | {pct(n_low/n_rep)} | {low_list} |")
    add("")
    add(f"- **全局统计基线**：综合重复率均值 **{pct(sum(sw)/n_rep)}** / 中位 **{pct(sw[n_rep//2])}**；严格字面重复率均值 **{pct(sum(sv)/n_rep)}** / 中位 **{pct(sv[n_rep//2])}**（去重命中 **{total_verb:,} / {total_clean:,}** 清洗字符）；跨报告去重重复图累计 **{total_dup_imgs} / {total_imgs}** 张（MD5 精确 {total_exact_imgs} + 仅视觉近似 {total_vis_imgs}，占比 **{pct(total_dup_imgs/total_imgs if total_imgs else 0)}**）。")
    if single_high_rows:
        sh_str = "、".join(f"`{x['short_id']}`（文{pct(x['verbatim_ratio'])}/图{pct(x['image_total_ratio'])}）" for x in single_high_rows)
        add(f"- **单维偏高预警（{len(single_high_rows)} 份）**：{sh_str}。")
    add("")

    # Section 3
    add(f"## 三、{n_rep}份报告重复性总排名表")
    add("")
    add("| 排名 | 编号与学生 | 课程 / 导师 | 课题名称 | 综合重复率 | 风险等级 | 文本字面重复率 | 文本改写参考率(all/纯改写) | 图片总重复率(精确+近似/总) | 主要重复来源（关系类型） |")
    add("| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |")
    for x in rows:
        ci = f"{x['course_name']} / {x['instructor']}" if (x["course_name"] or x["instructor"]) else "—"
        pn = esc_cell(x["project_name"]) if x["project_name"] else "—"
        img_str = f"{pct(x['image_total_ratio'])} ({x['exact_dup_images']}+{x['visual_dup_only_images']}/{x['total_images']})"
        para_str = f"{pct(x['paraphrase_all_ratio'])} / {pct(x['paraphrase_non_verbatim_ratio'])}"
        add(
            f"| {x['rank']} | {x['short_id']} | {ci} | {pn} "
            f"| **{pct(x['weighted_ratio'])}** | {x['tier_display']} | {pct(x['verbatim_ratio'])} | {para_str} | {img_str} | {esc_cell(x['main_src'])} |"
        )
    add("")

    # Section 4
    add("## 四、按课题分组对照视图")
    add("")
    if mf.get("has_any_metadata"):
        groups = defaultdict(list)
        for x in rows:
            groups[(x["norm_project"], x["instructor"], x["project_name"] or "（未标注课题）")].append(x)
        sorted_groups = sorted(groups.items(), key=lambda kv: (-max(m["weighted_ratio"] for m in kv[1]), -len(kv[1]), min(m["id"] for m in kv[1])))
        add("| 课题名称 | 导师 | 人数 | 成员（排名 / 综合率 / 字面率 / 图片总率） | 组内关键特征 |")
        add("| :--- | :--- | :---: | :--- | :--- |")
        for (_, inst, pname), members in sorted_groups:
            members.sort(key=lambda m: (-m["weighted_ratio"], m["id"]))
            m_str = "；".join(
                f"{m['short_id']}(#{m['rank']},{pct(m['weighted_ratio'])},文{pct(m['verbatim_ratio'])},图{pct(m['image_total_ratio'])})"
                for m in members
            )
            if len(members) == 1:
                note = "单人课题（无同组）"
            else:
                max_v = max_im = 0.0
                for i in range(len(members)):
                    for j in range(i + 1, len(members)):
                        pk = pkey(members[i]["id"], members[j]["id"])
                        if pk in text_pairs:
                            max_v = max(max_v, text_pairs[pk]["verbatim_a_in_b"], text_pairs[pk]["verbatim_b_in_a"])
                        if pk in img_pairs:
                            max_im = max(max_im, img_pairs[pk]["ratio_a"], img_pairs[pk]["ratio_b"])
                if max_v >= 0.40 and max_im >= 0.35:
                    note = "**图文双高重合**"
                elif max_im >= 0.40:
                    note = "同组图片高复用、文字重合较低"
                elif max_im >= 0.15 or max_v >= 0.08:
                    note = "同组部分图文共用"
                elif max_im > 0 or max_v >= 0.03:
                    note = "轻微共享少量素材/术语"
                else:
                    note = "组内基本独立完成"
            add(f"| {esc_cell(pname)} | {inst or '—'} | {len(members)} | {m_str} | {note} |")
    else:
        add("> 输入报告未包含 YAML 课题元数据，本次按「全量两两比对」呈现（不作同题/跨题细分）。")
    add("")

    # Section 5
    add("## 五、高风险与中风险（含单维偏高）配对明细与证据摘录")
    add("")
    focus_ids = {x["id"] for x in rows if x["tier"] in ("高风险", "中风险") or x["single_high"]}
    all_pks = set(text_pairs.keys()) | set(img_pairs.keys())
    detail_pairs = []
    for pk in all_pks:
        a, b = pk
        tp = text_pairs.get(pk)
        ip = img_pairs.get(pk)
        max_v = max(tp["verbatim_a_in_b"], tp["verbatim_b_in_a"]) if tp else 0.0
        max_im = max(ip["ratio_a"], ip["ratio_b"]) if ip else 0.0
        if ((a in focus_ids or b in focus_ids) and (max_v >= 0.03 or ip is not None)) or max_v >= 0.06 or max_im >= 0.25:
            detail_pairs.append((max_v * args.text_weight + max_im * args.image_weight, max_v, max_im, pk, tp, ip))
    detail_pairs.sort(key=lambda x: (-x[0], -x[1], -x[2], x[3]))

    add(f"> 共展开 **{len(detail_pairs)} 组**重点配对。")
    add("")
    for idx, (_, _, _, (a, b), tp, ip) in enumerate(detail_pairs, 1):
        ra, rb = row_by_id[a], row_by_id[b]
        rel = REL_CN.get((tp or ip)["relation_type"], (tp or ip)["relation_type"])
        add(f"### 5.{idx} `{ra['short_id']}` vs `{rb['short_id']}` — {rel}")
        add("")
        v_ab = pct(tp["verbatim_a_in_b"]) if tp else "<1.00%"
        v_ba = pct(tp["verbatim_b_in_a"]) if tp else "<1.00%"
        vc_a = f"{tp['verbatim_chars_a']:,}" if tp else "-"
        vc_b = f"{tp['verbatim_chars_b']:,}" if tp else "-"
        pa_ab = pct(tp["paraphrase_all_a_in_b"]) if tp else "0.00%"
        pa_ba = pct(tp["paraphrase_all_b_in_a"]) if tp else "0.00%"
        im_ab = f"{ip['dup_files_a']}/{ra['total_images']}（{pct(ip['ratio_a'])}，精确{ip['exact_count']}+近似{ip['visual_count']}）" if ip else "0"
        im_ba = f"{ip['dup_files_b']}/{rb['total_images']}（{pct(ip['ratio_b'])}，精确{ip['exact_count']}+近似{ip['visual_count']}）" if ip else "0"
        add(f"- **综合率 / 风险等级**：`{ra['short_id']}` {pct(ra['weighted_ratio'])}（{ra['tier_display']}） ｜ `{rb['short_id']}` {pct(rb['weighted_ratio'])}（{rb['tier_display']}）")
        add(f"- **文本字面重合（双向）**：`{ra['short_id']}` {v_ab}（{vc_a} 字） ｜ `{rb['short_id']}` {v_ba}（{vc_b} 字）")
        add(f"- **文本改写参考（双向 all）**：`{ra['short_id']}` {pa_ab} ｜ `{rb['short_id']}` {pa_ba}")
        add(f"- **图片确认重复（双向去重）**：`{ra['short_id']}` {im_ab} ｜ `{rb['short_id']}` {im_ba}")
        add("")
        if tp and tp.get("verbatim_excerpts"):
            excs = tp["verbatim_excerpts"][:5]
            add(f"**典型连续字面重复摘录（前 {len(excs)} 条）：**")
            add("")
            add(f"| 序号 | 清洗字数 | `{ra['short_id']}` 章节 | `{rb['short_id']}` 章节 | 重复文本摘录（节选） |")
            add("| :---: | :---: | :--- | :--- | :--- |")
            for eidx, ex in enumerate(excs, 1):
                add(f"| {eidx} | {ex['clean_len']} | {esc_cell(ex['section_a'])} | {esc_cell(ex['section_b'])} | {trunc(ex['text_a'], 180)} |")
            add("")
        if tp and tp.get("paraphrase_excerpts"):
            pexs = tp["paraphrase_excerpts"][:3]
            add(f"**高相似段落对照摘录（改写参考列，前 {len(pexs)} 条）：**")
            add("")
            add(f"| 序号 | 余弦分 | `{ra['short_id']}` 片段（章节） | `{rb['short_id']}` 片段（章节） |")
            add("| :---: | :---: | :--- | :--- |")
            for pidx, pe in enumerate(pexs, 1):
                add(f"| {pidx} | {pe['score']:.4f} | [{esc_cell(pe['section_a'])}] {trunc(pe['text_a'], 110)} | [{esc_cell(pe['section_b'])}] {trunc(pe['text_b'], 110)} |")
            add("")
        if ip and ip.get("matches"):
            add(f"**确认重复图片文件名对照（共 {len(ip['matches'])} 对）：**")
            add("")
            add(f"| `{ra['short_id']}` 文件 | `{rb['short_id']}` 文件 | 判定类型 | 格式/尺寸对比 | dHash / pHash / NCC | 说明与图注 |")
            add("| :--- | :--- | :---: | :--- | :---: | :--- |")
            for m in ip["matches"]:
                mt = fmt_match_type(m["match_type"], m["tier"])
                fs = f"{m['format_a']}({m['size_a']}) ↔ {m['format_b']}({m['size_b']})"
                sc = f"{m['dhash']} / {m['phash']} / {m['ncc']:.4f}"
                np_ = []
                if m.get("note"):
                    np_.append(m["note"])
                if m.get("caption_a"):
                    np_.append(f"A:{trunc(m['caption_a'], 28)}")
                add(f"| `{m['file_a']}` | `{m['file_b']}` | {mt} | {fs} | {sc} | {esc_cell('；'.join(np_)) or '-'} |")
            add("")

    # Section 6
    add("## 六、跨报告重复图片全量对照清单")
    add("")
    total_img_matches = sum(len(p["matches"]) for p in ir["pairs"])
    add(f"> 全库确认 **{len(ir['pairs'])} 组报告配对、{total_img_matches} 对图片匹配**（MD5 精确 {rc['total_cross_exact_match_pairs']} 对 + 视觉复核确认 {rc['total_cross_visual_match_pairs']} 对）。")
    add("")
    if ir["pairs"]:
        add("| 配对 | 关系类型 | 精确/近似 | 文件 A | 文件 B | 判定类型 | 格式与尺寸变化 | 复核说明 |")
        add("| :--- | :---: | :---: | :--- | :--- | :---: | :--- | :--- |")
        for p in ir["pairs"]:
            rel = REL_CN.get(p["relation_type"], p["relation_type"])
            cnt = f"{p['exact_count']}+{p['visual_count']}"
            for m in p["matches"]:
                mt = "MD5精确" if m["match_type"] == "exact_md5" else "视觉近似"
                fs = f"{m['format_a']}({m['size_a']}) ↔ {m['format_b']}({m['size_b']})"
                add(f"| `{p['short_a']}` vs `{p['short_b']}` | {rel} | {cnt} | `{m['file_a']}` | `{m['file_b']}` | {mt} | {fs} | {trunc(m.get('note', ''), 70)} |")
    else:
        add("- 未检出跨报告重复图片。")
    add("")

    # Section 7
    add("## 七、附注：单篇报告内部图片自重复排查结果")
    add("")
    add(f"> 不计入跨报告重复率。共排查单篇内部候选 **{rc['within_reviewed']} 对**，剔除 **{rc['within_rejected']} 对**，确认冗余自重复 **{rc['within_confirmed']} 对**：")
    add("")
    within_items = [(x["short_id"], wd) for x in rows for wd in x["within_report_dups"]]
    if within_items:
        add("| 报告 | 图片 A | 图片 B | dHash / pHash / NCC | 复核说明 |")
        add("| :--- | :--- | :--- | :---: | :--- |")
        for sid, wd in within_items:
            add(f"| `{sid}` | `{wd['file_a']}` | `{wd['file_b']}` | {wd['dhash']} / {wd['phash']} / {wd['ncc']:.4f} | {esc_cell(wd.get('note', ''))} |")
    else:
        add("- 未检出确认的单篇内部图片自重复。")
    add("")

    # Section 8
    add("## 八、核验与边界说明")
    add("")
    add(f"- **文本清洗校验**：全量导出摘录含排版噪音（`|---|`、`images/fig`、`imagesfig`、```` ``` ````）条数为 **{tnotes.get('syntax_noise_excerpts', 0)}**；清洗流图片路径渗漏为 **{len(tnotes.get('clean_chars_image_path_leaks', []))}**；跨题最高 TF-IDF 余弦相似度为 **{tnotes.get('max_cross_topic_cosine', 0):.4f}**。")
    add(f"- **参考文献截断边界**：有 **{len(tnotes.get('stripped_after_refs_reports', []))} 份**报告在 `参考文献` 后仍有章节（如附录/心得），已按统一口径一并排除。")
    rbs = ir["rejected_borderline_summary"]
    add(f"- **图片视觉复核**：全量比对 **{icfg['total_pairs_compared']:,}** 对；Tier 2 复核 {rc['tier2_reviewed']} 对（确认 {rc['tier2_confirmed']} / 剔除 {rc['tier2_rejected']}），Tier 3 复核 {rc['tier3_reviewed']} 对（确认 {rc['tier3_confirmed']} / 剔除 {rc['tier3_rejected']}）。")
    if rbs.get("by_category"):
        add("- **剔除误报分类**：" + "；".join(f"{k} {v} 对" for k, v in sorted(rbs["by_category"].items(), key=lambda kv: -kv[1])) + "。")
    add("")
    return "\n".join(lines)


def render_single_student_doc(target_row: dict, mf: dict, tr: dict, ir: dict, args, anonymize: bool, prev_summary: dict = None) -> str:
    rid = target_row["id"]
    sid = target_row["short_id"]
    wt_pct = int(round(args.text_weight * 100))
    wi_pct = int(round(args.image_weight * 100))

    lines: List[str] = []
    add = lines.append

    title_prefix = "个人重复率反馈单（脱敏版）" if anonymize else "学生报告重复率自查与合规优化清单"
    add(f"# {title_prefix} — `{sid}`")
    add("")
    if target_row["project_name"]:
        add(f"> 课题：{target_row['project_name']} ｜ 课程/导师：{target_row['course_name']} / {target_row['instructor']}")
    add(f"> 加权口径：`{wt_pct}% × 严格字面连续重复率 + {wi_pct}% × 图片总重复率(MD5 ∪ 视觉复核)`")
    add("")

    # 1. Summary
    add("## 一、当前判定摘要")
    add("")
    add("| 指标 | 当前数值 | 目标参考线 | 状态 |")
    add("| :--- | :---: | :---: | :---: |")
    w_ok = "✅ 达标" if target_row["weighted_ratio"] < args.mid else ("⚠️ 偏高" if target_row["weighted_ratio"] < args.high else "🚨 高风险")
    v_ok = "✅ 达标" if target_row["verbatim_ratio"] < args.single_high else "🚨 单维偏高"
    im_ok = "✅ 达标" if target_row["image_total_ratio"] < args.single_high else "🚨 单维偏高"
    add(f"| **综合重复率** | **{pct(target_row['weighted_ratio'])}** | < {pct(args.mid)}（低风险） | {w_ok}（{target_row['tier_display']}） |")
    add(f"| **严格字面重复率** | {pct(target_row['verbatim_ratio'])}（{target_row['verbatim_chars']:,} / {target_row['total_clean_chars']:,} 字） | < {pct(args.single_high)} | {v_ok} |")
    add(f"| **文本改写参考率(all/纯改写)** | {pct(target_row['paraphrase_all_ratio'])} / {pct(target_row['paraphrase_non_verbatim_ratio'])} | 参考列（不入总分） | — |")
    add(f"| **图片总重复率(精确+近似/总)** | {pct(target_row['image_total_ratio'])}（{target_row['exact_dup_images']}+{target_row['visual_dup_only_images']}/{target_row['total_images']}） | < {pct(args.single_high)} | {im_ok} |")
    add("")

    if target_row["weighted_ratio"] >= args.mid:
        gap = (target_row["weighted_ratio"] - args.mid) * 100.0
        add(f"- 距低风险目标线（{pct(args.mid)}）还需降低约 **{gap:.2f} 个百分点**。")
    if target_row["image_total_ratio"] >= args.single_high and target_row["total_images"] > 0:
        max_allowed = int(target_row["total_images"] * args.single_high)
        add(f"- 图片总重复率触发单维偏高：建议将无来源归属的跨报告重复图减少至 **{max_allowed} 张以内**（或补充独立实测/本人绘制图提高原创图占比）。")
    add("")

    # Before/after delta comparison
    if prev_summary:
        prev_map = prev_summary.get("per_report", {})
        prev_rec = prev_map.get(str(rid)) or prev_map.get(sid)
        if not prev_rec:
            # fallback match by short_id inside values
            for pv in prev_map.values():
                if pv.get("short_id") == sid:
                    prev_rec = pv
                    break
        if prev_rec:
            add("### 改稿前后复检对比")
            add("")
            add("| 指标 | 修改前 | 修改后 | 变化（Δ） |")
            add("| :--- | :---: | :---: | :---: |")
            add(f"| **综合重复率** | {pct(prev_rec['weighted_ratio'])} | **{pct(target_row['weighted_ratio'])}** | **{pp_delta(target_row['weighted_ratio'], prev_rec['weighted_ratio'])}** |")
            add(f"| 严格字面重复率 | {pct(prev_rec['verbatim_ratio'])} | {pct(target_row['verbatim_ratio'])} | {pp_delta(target_row['verbatim_ratio'], prev_rec['verbatim_ratio'])} |")
            add(f"| 图片总重复率 | {pct(prev_rec['image_total_ratio'])} | {pct(target_row['image_total_ratio'])} | {pp_delta(target_row['image_total_ratio'], prev_rec['image_total_ratio'])} |")
            d_img = target_row["total_dup_images"] - prev_rec["total_dup_images"]
            add(f"| 跨报告重复图数 | {prev_rec['total_dup_images']} 张 | {target_row['total_dup_images']} 张 | {'+' if d_img > 0 else ''}{d_img} 张 |")
            add("")

    # 2. Red lines
    add("## 二、合规优化红线（请务必遵守）")
    add("")
    add("> [!CAUTION]")
    add("> - **严禁机械洗稿**：禁止对命中段落做同义词替换、语序打乱或让 AI 改写他人文字以绕过查重。")
    add("> - **严禁伪装图片**：禁止对重复图片做裁边、调色、加滤镜、截图重存、PNG↔JPG 转码来规避哈希检测。")
    add("> - **严禁编造数据**：所有新增实测波形、图表、照片与调试过程必须源于本人真实实验记录。")
    add("> - **合规优化方式**：① 对本人承担模块回到实验笔记与代码独立撰写；② 补测本人工况/重拍本人实验图或重绘本人负责子电路；③ 对确属赛题官方图或小组共用硬件平台图，保留时须在图注与正文中明确注明来源与个人分工边界。")
    add("")

    # Build anonymized peer alias map
    alias_counters = defaultdict(int)
    alias_map: Dict[int, str] = {}

    def peer_label(pid: int, pshort: str, rel: str) -> str:
        if not anonymize:
            return f"`{pshort}`（{REL_CN.get(rel, rel)}）"
        if pid not in alias_map:
            r_cn = REL_CN.get(rel, "对照")
            alias_counters[r_cn] += 1
            alias_map[pid] = f"{r_cn}对照{chr(64 + alias_counters[r_cn])}"
        return alias_map[pid]

    # 3. Text checklist
    add("## 三、文本必改定位清单")
    add("")
    txt_items = []
    for p in tr["pairs"]:
        if p["id_a"] == rid:
            pid, pshort, rel = p["id_b"], p["short_b"], p["relation_type"]
            my_ratio = p["verbatim_a_in_b"]
            for ex in p.get("verbatim_excerpts", []):
                txt_items.append((ex["clean_len"], ex["section_a"], ex["line_a"], ex["text_a"], peer_label(pid, pshort, rel), my_ratio))
        elif p["id_b"] == rid:
            pid, pshort, rel = p["id_a"], p["short_a"], p["relation_type"]
            my_ratio = p["verbatim_b_in_a"]
            for ex in p.get("verbatim_excerpts", []):
                txt_items.append((ex["clean_len"], ex["section_b"], ex["line_b"], ex["text_b"], peer_label(pid, pshort, rel), my_ratio))

    txt_items.sort(key=lambda x: (-x[0], x[1]))
    if txt_items:
        add("| 优先级 | 所属章节（行号） | 连续字数 | 命中对象 | 本报告命中片段（节选） | 合规整改建议 |")
        add("| :---: | :--- | :---: | :--- | :--- | :--- |")
        for idx, (clen, sec, ln, txt, plab, _) in enumerate(txt_items[:15], 1):
            prio = "P0 必改" if clen >= 100 else "P1 核查"
            add(f"| {prio} | {esc_cell(sec)} (L{ln}) | {clen} | {plab} | {trunc(txt, 110)} | 基于本人实验数据/调试过程与负责模块独立重述 |")
    else:
        add("- 当前未检出单对 ≥ 3% 的显著连续重复文字片段（或仅含少量通用术语），文本部分保持良好。")
    add("")

    # 4. Image checklist
    add("## 四、图片分类整改清单")
    add("")
    img_items = []
    for p in ir["pairs"]:
        rel = p["relation_type"]
        if p["id_a"] == rid:
            plab = peer_label(p["id_b"], p["short_b"], rel)
            for m in p["matches"]:
                img_items.append((m["file_a"], m["match_type"], plab, rel, m.get("caption_a", ""), m.get("note", "")))
        elif p["id_b"] == rid:
            plab = peer_label(p["id_a"], p["short_a"], rel)
            for m in p["matches"]:
                img_items.append((m["file_b"], m["match_type"], plab, rel, m.get("caption_b", ""), m.get("note", "")))

    if img_items:
        # Deduplicate per file while preserving highest priority action
        add("| 本报告图片 | 判定类型 | 关联对象 | 分类建议 | 复核说明 / 图注 | 合规操作指引 |")
        add("| :--- | :---: | :--- | :---: | :--- | :--- |")
        seen_img_rows = set()
        for fname, mt, plab, rel, cap, note in sorted(img_items, key=lambda x: (0 if classify_img_action(x[5], x[3], x[4]).startswith("【高优先级") else 1, x[0])):
            key = (fname, plab)
            if key in seen_img_rows:
                continue
            seen_img_rows.add(key)
            cat = classify_img_action(note, rel, cap)
            mt_s = "MD5精确" if mt == "exact_md5" else "视觉近似"
            guide = (
                "补充本人独立测试工况波形/实物新拍，或明确主绘制人并重绘本人子模块"
                if "高优先级" in cat
                else "若确系官方赛题图/小组共用平台，请在图注与正文明确注明图源及个人分工"
            )
            desc = trunc(f"{note} {cap}".strip(), 60) or "-"
            add(f"| `{fname}` | {mt_s} | {plab} | {cat} | {desc} | {guide} |")
    else:
        add("- 未检出跨报告重复图片。")
    add("")

    if target_row["within_report_dups"]:
        add("### 附注：单篇内部冗余图片（不计入跨报告重复率）")
        add("")
        for wd in target_row["within_report_dups"]:
            add(f"- `{wd['file_a']}` vs `{wd['file_b']}`：{wd.get('note', '')}（建议保留最清晰一张，删除或替换为不同工况实测图）。")
        add("")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Render batch or student self-check Markdown duplication report.")
    parser.add_argument("--mode", required=True, choices=["batch", "self-check"])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--text", required=True)
    parser.add_argument("--images", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--text-weight", type=float, default=0.70)
    parser.add_argument("--image-weight", type=float, default=0.30)
    parser.add_argument("--high", type=float, default=0.30)
    parser.add_argument("--mid", type=float, default=0.15)
    parser.add_argument("--single-high", type=float, default=0.40)
    parser.add_argument("--target", default=None, help="Target report id or short_id for --mode self-check")
    parser.add_argument("--export-student-dir", default=None, help="Optional dir to export anonymized feedback cards (batch mode)")
    parser.add_argument("--compare-with", default=None, help="Optional previous summary.json for before/after delta")
    parser.add_argument("--save-summary", default=None, help="Optional path to save compact summary.json snapshot")
    args = parser.parse_args()

    if abs((args.text_weight + args.image_weight) - 1.0) > 1e-6:
        print(f"ERROR: --text-weight ({args.text_weight}) + --image-weight ({args.image_weight}) must equal 1.0.", file=sys.stderr)
        sys.exit(2)

    mf = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    tr = json.loads(Path(args.text).read_text(encoding="utf-8"))
    ir = json.loads(Path(args.images).read_text(encoding="utf-8"))

    # Mandatory visual review gate
    verify_visual_gate(ir)

    rows = compute_rows(mf, tr, ir, args.text_weight, args.image_weight, args.high, args.mid, args.single_high)

    # Save snapshot summary if requested
    if args.save_summary:
        summary = {
            "weights": {"text": args.text_weight, "image": args.image_weight},
            "thresholds": {"high": args.high, "mid": args.mid, "single_high": args.single_high},
            "per_report": {
                str(x["id"]): {
                    "id": x["id"],
                    "short_id": x["short_id"],
                    "weighted_ratio": round(x["weighted_ratio"], 6),
                    "tier": x["tier"],
                    "tier_display": x["tier_display"],
                    "verbatim_ratio": round(x["verbatim_ratio"], 6),
                    "paraphrase_all_ratio": round(x["paraphrase_all_ratio"], 6),
                    "image_exact_ratio": round(x["image_exact_ratio"], 6),
                    "image_total_ratio": round(x["image_total_ratio"], 6),
                    "total_dup_images": x["total_dup_images"],
                    "total_images": x["total_images"],
                }
                for x in rows
            },
        }
        sp = Path(args.save_summary).resolve()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Summary snapshot saved: {sp}")

    prev_summary = None
    if args.compare_with:
        prev_summary = json.loads(Path(args.compare_with).read_text(encoding="utf-8"))

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if args.mode == "batch":
        content = render_batch(mf, tr, ir, rows, args)
        out_path.write_text(content, encoding="utf-8")
        print(f"Batch report written: {out_path} ({len(rows)} reports)")

        if args.export_student_dir:
            sdir = Path(args.export_student_dir).resolve()
            sdir.mkdir(parents=True, exist_ok=True)
            exported = 0
            for x in rows:
                if x["tier"] in ("高风险", "中风险") or x["single_high"]:
                    sc = render_single_student_doc(x, mf, tr, ir, args, anonymize=True, prev_summary=prev_summary)
                    safe_name = re.sub(r'[\\/:*?"<>|]', "_", x["short_id"])
                    (sdir / f"{safe_name}-个人反馈单.md").write_text(sc, encoding="utf-8")
                    exported += 1
            print(f"Exported {exported} anonymized student feedback card(s) to {sdir}")
    else:
        target_row = None
        if args.target:
            for x in rows:
                if str(x["id"]) == str(args.target) or x["short_id"] == args.target or x["student_name"] == args.target:
                    target_row = x
                    break
            if not target_row:
                print(f"ERROR: --target '{args.target}' not found in manifest ({[r['short_id'] for r in rows]}).", file=sys.stderr)
                sys.exit(2)
        else:
            target_row = rows[0]

        content = render_single_student_doc(target_row, mf, tr, ir, args, anonymize=False, prev_summary=prev_summary)
        content += "\n## 五、改后复检参考命令\n\n"
        content += "完成修改后，可将新报告放入独立目录重新执行流程，并在渲染时附带 `--compare-with <首次summary.json>` 自动生成降幅对比表。\n"
        out_path.write_text(content, encoding="utf-8")
        print(f"Self-check report written: {out_path} (target={target_row['short_id']}, weighted={pct(target_row['weighted_ratio'])})")


if __name__ == "__main__":
    main()
