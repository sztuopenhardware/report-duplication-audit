#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Automated self-audit verifier for generated duplication reports (batch and self-check modes).

Checks:
1. Completeness & scope (all manifest reports present, image totals match disk)
2. Mathematical consistency (ratios, weighted sum <= 0.1pp, sort order, risk tier labels)
3. Zero syntax noise & valid Markdown tables
4. Evidence traceability & mandatory visual review gate (all cited images exist on disk)
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List


def parse_pct(s: str) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)%", s)
    if not m:
        raise ValueError(f"Cannot parse pct from: {s!r}")
    return float(m.group(1)) / 100.0


def verify_tables_structure(md_text: str) -> List[str]:
    issues = []
    lines = md_text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("|") and line.endswith("|") and i + 1 < len(lines):
            sep = lines[i + 1].strip()
            if re.match(r"^\|[\s:\-\|]+\|$", sep):
                # Count unescaped pipes
                def col_count(ln: str) -> int:
                    return len(re.split(r"(?<!\\)\|", ln)) - 2
                hdr_cols = col_count(line)
                sep_cols = col_count(sep)
                if hdr_cols != sep_cols:
                    issues.append(f"Table L{i+1}: header cols ({hdr_cols}) != sep cols ({sep_cols})")
                j = i + 2
                while j < len(lines) and lines[j].strip().startswith("|") and lines[j].strip().endswith("|"):
                    rc = col_count(lines[j].strip())
                    if rc != hdr_cols:
                        issues.append(f"Table L{j+1}: row cols ({rc}) != header cols ({hdr_cols})")
                    j += 1
                i = j
                continue
        i += 1
    return issues


def main():
    parser = argparse.ArgumentParser(description="Verify generated duplication audit report.")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--text", required=True)
    parser.add_argument("--images", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--mode", default="batch", choices=["batch", "self-check"])
    parser.add_argument("--text-weight", type=float, default=0.70)
    parser.add_argument("--image-weight", type=float, default=0.30)
    parser.add_argument("--high", type=float, default=0.30)
    parser.add_argument("--mid", type=float, default=0.15)
    parser.add_argument("--single-high", type=float, default=0.40)
    args = parser.parse_args()

    mf = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    tr = json.loads(Path(args.text).read_text(encoding="utf-8"))
    ir = json.loads(Path(args.images).read_text(encoding="utf-8"))
    md_text = Path(args.report).read_text(encoding="utf-8")

    failures: List[str] = []
    rep_by_sid = {r["short_id"]: r for r in mf["reports"]}

    # Check 1: Visual review gate & disk image count integrity
    if ir.get("config", {}).get("visual_review_verified") is not True:
        failures.append("CHECK 4 FAIL: image_results.json missing visual_review_verified == true")

    disk_img_total = 0
    for r in mf["reports"]:
        abs_list = r.get("image_abs_paths")
        if abs_list:
            existing = sum(1 for p in abs_list if Path(p).is_file())
        else:
            existing = sum(1 for f in r["image_files"] if (Path(r["images_dir"]) / f).is_file())
        if existing != r["image_count"]:
            failures.append(f"CHECK 1 FAIL: {r['short_id']} disk images={existing} != manifest={r['image_count']}")
        disk_img_total += existing

    if disk_img_total != mf["total_images"]:
        failures.append(f"CHECK 1 FAIL: total disk images={disk_img_total} != manifest={mf['total_images']}")

    # Check 2: Parse tables & math consistency
    tbl_issues = verify_tables_structure(md_text)
    failures.extend(f"CHECK 3 FAIL: {x}" for x in tbl_issues)

    if args.mode == "batch":
        # Parse Section 3 ranking table
        sec3_m = re.search(r"## 三、.*?总排名表([\s\S]*?)## 四、", md_text)
        if not sec3_m:
            failures.append("CHECK 1 FAIL: Cannot locate Section 3 ranking table")
        else:
            parsed_rows = []
            for line in sec3_m.group(1).splitlines():
                s = line.strip()
                if not s.startswith("|") or not s.endswith("|"):
                    continue
                cols = [c.strip() for c in re.split(r"(?<!\\)\|", s)[1:-1]]
                if len(cols) == 10 and cols[0].isdigit():
                    parsed_rows.append(cols)
            if len(parsed_rows) != mf["report_count"]:
                failures.append(f"CHECK 1 FAIL: Ranking table rows={len(parsed_rows)} != manifest={mf['report_count']}")
            prev_w = 10.0
            seen_sids = set()
            table_img_sum = 0
            for cols in parsed_rows:
                sid = cols[1]
                seen_sids.add(sid)
                w = parse_pct(cols[4])
                tier_disp = cols[5]
                v = parse_pct(cols[6])
                im_m = re.match(r"(\d+(?:\.\d+)?)%\s*\((\d+)\+(\d+)/(\d+)\)", cols[8])
                if not im_m:
                    failures.append(f"CHECK 2 FAIL: {sid} bad image cell {cols[8]!r}")
                    continue
                im_ratio = float(im_m.group(1)) / 100.0
                im_e = int(im_m.group(2))
                im_vo = int(im_m.group(3))
                im_tot = int(im_m.group(4))
                table_img_sum += im_tot
                if im_tot > 0:
                    exp_im = (im_e + im_vo) / im_tot
                    if abs(im_ratio - exp_im) > 0.0002:
                        failures.append(f"CHECK 2 FAIL: {sid} img ratio {im_ratio:.4f} != {exp_im:.4f}")
                    if im_e > im_e + im_vo or im_e + im_vo > im_tot:
                        failures.append(f"CHECK 2 FAIL: {sid} invalid img counts {im_e}+{im_vo}/{im_tot}")
                exp_w = args.text_weight * v + args.image_weight * im_ratio
                if abs(w - exp_w) > 0.001:
                    failures.append(f"CHECK 2 FAIL: {sid} weighted {w:.4f} != expected {exp_w:.4f}")
                if w > prev_w + 1e-6:
                    failures.append(f"CHECK 2 FAIL: {sid} not in descending order ({w:.4f} > {prev_w:.4f})")
                prev_w = w
                exp_tier = "高风险" if w >= args.high else ("中风险" if w >= args.mid else "低风险")
                exp_sh = (w < args.high) and (v >= args.single_high or im_ratio >= args.single_high)
                exp_disp = f"{exp_tier}（单维偏高）" if exp_sh else exp_tier
                if tier_disp != exp_disp:
                    failures.append(f"CHECK 2 FAIL: {sid} tier '{tier_disp}' != expected '{exp_disp}'")
            if seen_sids != set(rep_by_sid.keys()):
                failures.append(f"CHECK 1 FAIL: Ranking short_ids mismatch manifest")
            if table_img_sum != mf["total_images"]:
                failures.append(f"CHECK 1 FAIL: Table image sum={table_img_sum} != {mf['total_images']}")
    else:
        # self-check: verify summary table metrics present
        m_w = re.search(r"\|\s*\*\*综合重复率\*\*\s*\|\s*\*\*(\d+(?:\.\d+)?)%\*\*", md_text)
        m_v = re.search(r"\|\s*\*\*严格字面重复率\*\*\s*\|\s*(\d+(?:\.\d+)?)%", md_text)
        m_i = re.search(r"\|\s*\*\*图片总重复率[^|]*\|\s*(\d+(?:\.\d+)?)%", md_text)
        if not (m_w and m_v and m_i):
            failures.append("CHECK 2 FAIL: Missing summary metric rows in self-check report")
        else:
            w = float(m_w.group(1)) / 100.0
            v = float(m_v.group(1)) / 100.0
            im_r = float(m_i.group(1)) / 100.0
            exp_w = args.text_weight * v + args.image_weight * im_r
            if abs(w - exp_w) > 0.001:
                failures.append(f"CHECK 2 FAIL: self-check weighted {w:.4f} != expected {exp_w:.4f}")

    # Check 3: Zero syntax noise in text_results
    if tr.get("calibration_notes", {}).get("syntax_noise_excerpts", 0) != 0:
        failures.append(f"CHECK 3 FAIL: syntax_noise_excerpts={tr['calibration_notes']['syntax_noise_excerpts']}")
    if tr.get("calibration_notes", {}).get("clean_chars_image_path_leaks"):
        failures.append(f"CHECK 3 FAIL: image path leaks in clean_chars: {tr['calibration_notes']['clean_chars_image_path_leaks']}")

    # Check 4: Verify all cited image files in image_results.json exist on disk
    for p in ir.get("pairs", []):
        ra = rep_by_sid.get(p["short_a"])
        rb = rep_by_sid.get(p["short_b"])
        if not ra or not rb:
            continue
        files_a = set(ra["image_files"])
        files_b = set(rb["image_files"])
        for m in p.get("matches", []):
            if m["file_a"] not in files_a:
                failures.append(f"CHECK 4 FAIL: Missing image {ra['short_id']}/{m['file_a']}")
            if m["file_b"] not in files_b:
                failures.append(f"CHECK 4 FAIL: Missing image {rb['short_id']}/{m['file_b']}")

    if failures:
        print(f"AUDIT FAILED ({len(failures)} issue(s)):", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        sys.exit(1)

    print(f"AUDIT PASSED (4/4 checks): mode={args.mode}, reports={mf['report_count']}, images={mf['total_images']}, visual_review_verified=True")


if __name__ == "__main__":
    main()
