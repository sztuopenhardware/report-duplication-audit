#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Generalized manifest scanner for Markdown + local image report duplication auditing.

Supports:
- Primary layout: per-report subdirectories under --input-dir (with images/, figs/, assets/, etc.)
- Fallback flat layout: multiple .md files directly inside --input-dir
- Optional YAML frontmatter (gracefully degrades to unclassified all-pairs if missing)
- Flexible --exclude file globs (default: "*申请表*") and --exclude-dirs
"""
import argparse
import fnmatch
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Set, Tuple

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".mpo"}
DEFAULT_EXCLUDE_FILES = ["*申请表*"]
DEFAULT_EXCLUDE_DIRS = ["学生修改", ".agents", ".git", "__pycache__", ".claude", ".cursor", "node_modules"]

RE_YAML = re.compile(r"^---\r?\n(.*?)\r?\n---", re.S)
RE_MD_IMG = re.compile(r"!\[(?:\\.|[^\[\]]|\[[^\]]*\])*\]\(([^)]+)\)")
RE_HTML_IMG = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.I)


def parse_frontmatter(text: str) -> dict:
    m = RE_YAML.match(text)
    fm = {}
    if not m:
        return fm
    for line in m.group(1).splitlines():
        km = re.match(r'^([a-zA-Z0-9_-]+):\s*"?(.*?)"?\s*$', line)
        if km:
            val = km.group(2).strip()
            if val.startswith("'") and val.endswith("'") and len(val) >= 2:
                val = val[1:-1]
            fm[km.group(1)] = val
    return fm


def parse_yaml_figure_groups(text: str) -> List[str]:
    m = RE_YAML.match(text)
    if not m:
        return []
    refs: List[str] = []
    in_figures = False
    for line in m.group(1).splitlines():
        if re.match(r"^figures:\s*$", line):
            in_figures = True
            continue
        if in_figures:
            if re.match(r"^[A-Za-z0-9_-]+:", line):
                in_figures = False
                continue
            mg = re.search(r"group:\s*\[([^\]]+)\]", line)
            if mg:
                for x in mg.group(1).split(","):
                    item = x.strip().strip("\"'")
                    if item:
                        refs.append(item)
    return refs


def norm_project(name: str) -> str:
    return re.sub(r"\s+", "", name or "").lower()


def matches_any(name: str, patterns: List[str]) -> bool:
    for pat in patterns:
        if fnmatch.fnmatch(name, pat):
            return True
    return False


def natural_key(s: str):
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", s)]


def extract_local_img_refs(md_text: str, md_dir: Path, report_root: Path) -> List[Path]:
    raw_refs: List[str] = []
    for m in RE_MD_IMG.finditer(md_text):
        target = m.group(1).strip()
        if not target:
            continue
        # Strip optional markdown title
        target = re.split(r'\s+["\']', target, maxsplit=1)[0].strip()
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1].strip()
        raw_refs.append(target)
    for m in RE_HTML_IMG.finditer(md_text):
        raw_refs.append(m.group(1).strip())

    yaml_figs = parse_yaml_figure_groups(md_text)

    resolved: List[Path] = []
    seen: Set[str] = set()

    def try_add(p: Path):
        try:
            rp = p.resolve()
        except Exception:
            return
        key = str(rp).lower()
        if key in seen:
            return
        if rp.is_file() and rp.suffix.lower() in IMAGE_EXTS:
            # Guard against escaping outside report_root (or md_dir parent for flat layouts)
            seen.add(key)
            resolved.append(rp)

    for ref in raw_refs:
        if re.match(r"^(https?:|data:|file:)", ref, re.I):
            continue
        # URL-decode simple %20
        ref_clean = ref.replace("%20", " ")
        try_add(md_dir / ref_clean)

    # YAML figures entries may be bare filenames inside images/ or relative to md_dir
    for yf in yaml_figs:
        cand = md_dir / yf
        if cand.is_file():
            try_add(cand)
        else:
            for sub in ("images", "imgs", "figs", "figures", "assets"):
                try_add(md_dir / sub / yf)
            # fallback recursive match inside report_root
            if report_root.is_dir():
                for found in report_root.rglob(yf):
                    if found.is_file():
                        try_add(found)
                        break

    return resolved


def discover_images_for_report(md_path: Path, md_text: str, is_subdir_layout: bool, single_md_in_dir: bool) -> Tuple[Path, List[str], List[str]]:
    md_dir = md_path.parent
    abs_set: Dict[str, Path] = {}

    for p in extract_local_img_refs(md_text, md_dir, md_dir):
        abs_set[str(p).lower()] = p

    # For per-report subdirectory with a single qualifying md, also scan local image subdirectories
    if is_subdir_layout and single_md_in_dir:
        for child in sorted(md_dir.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                for p in sorted(child.rglob("*")):
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                        abs_set[str(p.resolve()).lower()] = p.resolve()
            elif child.is_file() and child.suffix.lower() in IMAGE_EXTS:
                abs_set[str(child.resolve()).lower()] = child.resolve()

    # Build clean relative display names
    pairs: List[Tuple[str, str]] = []
    # Check if all images live inside a single images/ dir (for clean baseline naming like fig01.png)
    all_paths = list(abs_set.values())
    single_images_dir = (
        len(all_paths) > 0
        and all(p.parent == (md_dir / "images").resolve() for p in all_paths)
    )
    if single_images_dir:
        images_dir = md_dir / "images"
        for p in all_paths:
            pairs.append((p.name, str(p)))
    else:
        images_dir = md_dir
        for p in all_paths:
            try:
                rel = p.relative_to(md_dir).as_posix()
            except ValueError:
                rel = p.name
            pairs.append((rel, str(p)))

    pairs.sort(key=lambda kv: kv[0])
    rel_paths = [kv[0] for kv in pairs]
    abs_paths = [kv[1] for kv in pairs]
    return images_dir, rel_paths, abs_paths


def make_short_id(dir_name: str, md_name: str, fm: dict, is_subdir: bool, single_md: bool) -> str:
    if is_subdir and single_md:
        # Match patterns like "1周浩浩-基于..." -> "1周浩浩"
        if re.match(r"^\d+", dir_name) and "-" in dir_name:
            return dir_name.split("-", 1)[0]
        if fm.get("student-name"):
            return fm["student-name"]
        return dir_name
    stem = Path(md_name).stem
    if fm.get("student-name"):
        return fm["student-name"]
    if re.match(r"^\d+", stem) and "-" in stem:
        return stem.split("-", 1)[0]
    return stem


def main():
    parser = argparse.ArgumentParser(description="Scan report directory and build manifest.json.")
    parser.add_argument("--input-dir", required=True, help="Root directory containing reports")
    parser.add_argument("--out", required=True, help="Output manifest JSON path")
    parser.add_argument("--exclude", action="append", default=None, help="Glob pattern(s) for excluded .md filenames (default: *申请表*)")
    parser.add_argument("--exclude-dirs", action="append", default=None, help="Directory name(s)/glob(s) to exclude")
    parser.add_argument("--include-subdirs-only", action="store_true", help="Only scan subdirectories, ignore top-level .md files")
    args = parser.parse_args()

    input_dir = Path(args.input_dir).resolve()
    if not input_dir.is_dir():
        print(f"ERROR: --input-dir does not exist or is not a directory: {input_dir}", file=sys.stderr)
        sys.exit(2)

    exclude_files = args.exclude if args.exclude is not None else list(DEFAULT_EXCLUDE_FILES)
    exclude_dirs = list(DEFAULT_EXCLUDE_DIRS)
    if args.exclude_dirs:
        for ed in args.exclude_dirs:
            for item in ed.split(","):
                if item.strip():
                    exclude_dirs.append(item.strip())

    entries = []

    # 1) Primary layout: per-report subdirectories
    subdirs = [
        d for d in sorted(input_dir.iterdir(), key=lambda p: natural_key(p.name))
        if d.is_dir() and not matches_any(d.name, exclude_dirs) and not d.name.startswith(".")
    ]
    for sd in subdirs:
        mds = [
            f for f in sorted(sd.iterdir(), key=lambda p: natural_key(p.name))
            if f.is_file() and f.suffix.lower() == ".md" and not matches_any(f.name, exclude_files)
        ]
        if not mds:
            continue
        single_md = len(mds) == 1
        for md_path in mds:
            entries.append((sd, md_path, True, single_md))

    # 2) Fallback flat layout: if no subdir reports found and not --include-subdirs-only
    if not entries and not args.include_subdirs_only:
        flat_mds = [
            f for f in sorted(input_dir.iterdir(), key=lambda p: natural_key(p.name))
            if f.is_file() and f.suffix.lower() == ".md" and not matches_any(f.name, exclude_files)
        ]
        for md_path in flat_mds:
            entries.append((input_dir, md_path, False, False))

    if len(entries) < 2:
        print(
            f"ERROR: Found only {len(entries)} qualifying report(s) in {input_dir}. Need at least 2 reports to compare.",
            file=sys.stderr,
        )
        sys.exit(2)

    # Check if all entries are subdir layout with leading integers (preserves exact baseline IDs)
    all_leading_int = all(is_sub and bool(re.match(r"^(\d+)", sd.name)) for sd, _, is_sub, _ in entries)
    if all_leading_int:
        entries.sort(key=lambda t: (int(re.match(r"^(\d+)", t[0].name).group(1)), t[1].name))
        # Ensure unique leading integers before using them as IDs
        lead_ids = [int(re.match(r"^(\d+)", t[0].name).group(1)) for t in entries]
        use_leading_int_ids = len(set(lead_ids)) == len(lead_ids)
    else:
        entries.sort(key=lambda t: (natural_key(t[0].name), natural_key(t[1].name)))
        use_leading_int_ids = False

    reports = []
    short_id_counts: Dict[str, int] = {}
    for idx, (sd, md_path, is_sub, single_md) in enumerate(entries, 1):
        rid = int(re.match(r"^(\d+)", sd.name).group(1)) if use_leading_int_ids else idx
        raw = md_path.read_text(encoding="utf-8", errors="replace")
        fm = parse_frontmatter(raw)
        proj = fm.get("project-name", "")
        inst = fm.get("instructor", "")
        has_meta = bool(proj)

        images_dir, img_rel_paths, img_abs_paths = discover_images_for_report(md_path, raw, is_sub, single_md)
        base_sid = make_short_id(sd.name, md_path.name, fm, is_sub, single_md)
        short_id_counts[base_sid] = short_id_counts.get(base_sid, 0) + 1
        short_id = base_sid if short_id_counts[base_sid] == 1 else f"{base_sid}_{rid}"

        reports.append({
            "id": rid,
            "dir_name": sd.name,
            "short_id": short_id,
            "md_name": md_path.name,
            "md_path": str(md_path.resolve()),
            "images_dir": str(images_dir.resolve()),
            "image_files": img_rel_paths,
            "image_abs_paths": img_abs_paths,
            "image_count": len(img_rel_paths),
            "has_metadata": has_meta,
            "course_name": fm.get("course-name", ""),
            "course_code": fm.get("course-code", ""),
            "project_name": proj,
            "norm_project": norm_project(proj),
            "instructor": inst,
            "student_name": fm.get("student-name", ""),
            "student_id": fm.get("student-id", ""),
            "class_name": fm.get("class-name", ""),
        })

    # Ensure no duplicate short_ids even if first occurrence collided with later
    seen_sids: Set[str] = set()
    for r in reports:
        if r["short_id"] in seen_sids:
            r["short_id"] = f"{r['short_id']}_{r['id']}"
        seen_sids.add(r["short_id"])

    same_group_pairs: List[str] = []
    cross_inst_pairs: List[str] = []
    unclassified_pairs: List[str] = []
    for i in range(len(reports)):
        for j in range(i + 1, len(reports)):
            a, b = reports[i], reports[j]
            key = f"{a['id']}-{b['id']}"
            if a["norm_project"] and b["norm_project"]:
                if a["norm_project"] == b["norm_project"]:
                    if a["instructor"] and b["instructor"] and a["instructor"] == b["instructor"]:
                        same_group_pairs.append(key)
                    elif a["instructor"] != b["instructor"]:
                        cross_inst_pairs.append(key)
                    else:
                        same_group_pairs.append(key)
            else:
                unclassified_pairs.append(key)

    total_imgs = sum(r["image_count"] for r in reports)
    manifest = {
        "base_dir": str(input_dir),
        "report_count": len(reports),
        "total_images": total_imgs,
        "has_any_metadata": any(r["has_metadata"] for r in reports),
        "exclude_files": exclude_files,
        "exclude_dirs": exclude_dirs,
        "relations": {
            "rule": (
                "同题同组: norm_project相同且instructor相同; "
                "跨导师同名题: norm_project相同且instructor不同; "
                "完全跨题: norm_project不同; "
                "全量比对: 任一方缺少YAML课题元数据"
            ),
            "same_group_pairs": same_group_pairs,
            "cross_instructor_same_topic_pairs": cross_inst_pairs,
            "unclassified_pairs": unclassified_pairs,
        },
        "reports": reports,
    }

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Manifest written: {out_path}")
    print(f"Reports: {len(reports)}, Total images: {total_imgs}")
    print(
        f"Relations -> same_group: {len(same_group_pairs)}, "
        f"cross_instructor_same_topic: {len(cross_inst_pairs)}, "
        f"unclassified(no YAML): {len(unclassified_pairs)}"
    )


if __name__ == "__main__":
    main()
