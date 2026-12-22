#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Two-stage image duplication analyzer with MANDATORY multimodal visual review gate.

Stage 1 (extract):
  Extracts MD5 + dHash + vHash + pHash (32x32 2D DCT) + 64x64 NCC + RGB 16-bin histogram,
  classifies cross-report candidates into Tier 1 (exact MD5), Tier 2 (strong visual),
  Tier 3 (borderline visual), and within-report candidates, generates side-by-side contact
  sheets under <work-dir>/img_review/, and outputs image_candidates.json + decisions_template.json.

Stage 2 (finalize):
  HARD GATE: Refuses to run (exit code 2) unless --decisions exists and EVERY Tier 2, Tier 3,
  and within-report candidate has a finalized non-PENDING verdict!
  Supports matching decisions by review ID (T2-001, T3-001, W-001) OR by stable pair signature
  ("short_a::file_a||short_b::file_b").
"""
import argparse
import hashlib
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps


VALID_CROSS_VERDICTS = {"confirmed_visual_dup", "rejected_false_positive"}
VALID_WITHIN_VERDICTS = {"confirmed_within_dup", "sequential_distinct", "rejected_false_positive"}

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def load_font(size: int):
    for fp in FONT_CANDIDATES:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


def build_dct_matrix(n: int = 32) -> np.ndarray:
    mat = np.zeros((n, n), dtype=np.float64)
    factor = math.pi / n
    for k in range(n):
        alpha = math.sqrt(1.0 / n) if k == 0 else math.sqrt(2.0 / n)
        for i in range(n):
            mat[k, i] = alpha * math.cos((i + 0.5) * k * factor)
    return mat


DCT32 = build_dct_matrix(32)


def load_rgb_clean(path: Path) -> Tuple[Image.Image, str, Tuple[int, int]]:
    with Image.open(path) as im:
        orig_format = (im.format or path.suffix.lstrip(".")).upper()
        im = ImageOps.exif_transpose(im)
        orig_size = im.size
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            rgb = Image.alpha_composite(bg, rgba).convert("RGB")
        else:
            rgb = im.convert("RGB")
        return rgb, orig_format, orig_size


def extract_captions(md_path: Path) -> Dict[str, str]:
    captions: Dict[str, str] = {}
    if not md_path.exists():
        return captions
    text = md_path.read_text(encoding="utf-8", errors="replace")

    fm_match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    if fm_match:
        fm = fm_match.group(1)
        cur_files: List[str] = []
        in_figures = False
        for line in fm.splitlines():
            if re.match(r"^figures:\s*$", line):
                in_figures = True
                continue
            if in_figures:
                if re.match(r"^[A-Za-z0-9_-]+:", line):
                    in_figures = False
                    continue
                mg = re.search(r"group:\s*\[([^\]]+)\]", line)
                if mg:
                    cur_files = [x.strip().strip("\"'") for x in mg.group(1).split(",") if x.strip()]
                    continue
                mc = re.search(r'caption:\s*"?([^"\r\n]+)"?', line)
                if mc and cur_files:
                    cap = mc.group(1).strip()
                    for f in cur_files:
                        captions.setdefault(os.path.basename(f), f"[组图] {cap}")
                    cur_files = []

    for m in re.finditer(r"!\[((?:\\.|[^\[\]]|\[[^\]]*\])*)\]\(([^)]+)\)", text):
        cap = m.group(1).strip()
        target = m.group(2).strip().split()[0]
        fname = os.path.basename(target)
        if cap:
            captions[fname] = cap
    return captions


def pack_bits_hex(bits: np.ndarray) -> str:
    val = 0
    for b in bits.astype(bool).ravel():
        val = (val << 1) | int(b)
    return f"{val:016x}"


def compute_fingerprint(path: Path) -> dict:
    raw_bytes = path.read_bytes()
    md5 = hashlib.md5(raw_bytes).hexdigest()
    rgb, orig_format, (w, h) = load_rgb_clean(path)
    gray = rgb.convert("L")

    g_d = np.asarray(gray.resize((9, 8), Image.Resampling.LANCZOS), dtype=np.float32)
    dhash_bits = (g_d[:, 1:] > g_d[:, :-1]).ravel()

    g_v = np.asarray(gray.resize((8, 9), Image.Resampling.LANCZOS), dtype=np.float32)
    vhash_bits = (g_v[1:, :] > g_v[:-1, :]).ravel()

    g_32 = np.asarray(gray.resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    dct_low = (DCT32 @ g_32 @ DCT32.T)[:8, :8]
    ac = dct_low.ravel()[1:]
    phash_bits = ac > np.median(ac)

    g_64 = np.asarray(gray.resize((64, 64), Image.Resampling.LANCZOS), dtype=np.float32) / 255.0
    g_flat = g_64.ravel()
    g_zero = g_flat - g_flat.mean()
    norm = float(np.linalg.norm(g_zero))
    g_unit = g_zero / norm if norm > 1e-8 else np.zeros_like(g_zero)

    rgb_arr = np.asarray(rgb, dtype=np.uint8)
    hists = []
    for c in range(3):
        hc, _ = np.histogram(rgb_arr[:, :, c], bins=16, range=(0, 256))
        hists.append(hc.astype(np.float32))
    c_vec = np.concatenate(hists)
    cnorm = float(np.linalg.norm(c_vec))
    c_unit = c_vec / cnorm if cnorm > 1e-8 else np.zeros_like(c_vec)

    return {
        "md5": md5,
        "file_size": len(raw_bytes),
        "format": orig_format,
        "width": w,
        "height": h,
        "dhash_bits": dhash_bits.astype(np.uint8),
        "vhash_bits": vhash_bits.astype(np.uint8),
        "phash_bits": phash_bits.astype(np.uint8),
        "dhash_hex": pack_bits_hex(dhash_bits),
        "vhash_hex": pack_bits_hex(vhash_bits),
        "phash_hex": pack_bits_hex(phash_bits),
        "g_flat": g_flat,
        "g_unit": g_unit,
        "c_unit": c_unit,
    }


def pair_sig(short_a: str, file_a: str, short_b: str, file_b: str) -> str:
    left = f"{short_a}::{file_a}"
    right = f"{short_b}::{file_b}"
    return f"{left}||{right}" if left <= right else f"{right}||{left}"


def get_rel_type(a: int, b: int, same_set: set, cross_inst_set: set, unclassified_set: set) -> str:
    k = f"{min(a, b)}-{max(a, b)}"
    if k in same_set:
        return "same_group"
    if k in cross_inst_set:
        return "cross_instructor_same_topic"
    if k in unclassified_set:
        return "unclassified"
    return "cross_topic"


def fit_image(rgb: Image.Image, max_w: int, max_h: int) -> Image.Image:
    w, h = rgb.size
    if w == 0 or h == 0:
        return rgb
    scale = min(max_w / w, max_h / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    return rgb.resize((nw, nh), Image.Resampling.LANCZOS)


def shorten(s: str, max_len: int = 48) -> str:
    s = re.sub(r"\s+", " ", (s or "")).strip()
    return s if len(s) <= max_len else s[:max_len] + "…"


def render_contact_sheets(pairs: List[dict], prefix: str, out_dir: Path, per_sheet: int = 8) -> List[str]:
    if not pairs:
        return []
    font_title = load_font(17)
    font_hdr = load_font(13)
    font_txt = load_font(12)

    cell_w, cell_h = 420, 260
    margin, gap = 14, 16
    row_hdr_h, row_cap_h = 46, 22
    row_h = row_hdr_h + cell_h + row_cap_h + 10
    sheet_w = margin * 2 + cell_w * 2 + gap
    title_h = 40

    sheet_files: List[str] = []
    total_sheets = math.ceil(len(pairs) / per_sheet)
    for s_idx in range(total_sheets):
        chunk = pairs[s_idx * per_sheet:(s_idx + 1) * per_sheet]
        sheet_h = title_h + len(chunk) * (row_h + 8) + margin
        canvas = Image.new("RGB", (sheet_w, sheet_h), (244, 246, 249))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, 0, sheet_w, title_h], fill=(30, 41, 59))
        draw.text(
            (margin, 10),
            f"{prefix.upper()} Review Sheet {s_idx + 1}/{total_sheets}  ({len(chunk)} pairs)",
            fill=(255, 255, 255),
            font=font_title,
        )

        y = title_h + 8
        for pair in chunk:
            draw.rectangle([margin - 4, y, sheet_w - margin + 4, y + row_h], fill=(255, 255, 255), outline=(203, 213, 225))
            rid = pair["review_id"]
            rel = pair["relation_type"]
            tag_col = (180, 83, 9) if rel == "cross_topic" else ((29, 78, 216) if rel == "same_group" else (15, 118, 110))
            hdr1 = f"[{rid}]  {pair['short_a']} : {pair['file_a']}   VS   {pair['short_b']} : {pair['file_b']}   ({rel})"
            hdr2 = (
                f"A: {pair['format_a']} {pair['size_a']} | B: {pair['format_b']} {pair['size_b']} | "
                f"dHash={pair['dhash']} pHash={pair['phash']} NCC={pair['ncc']:.4f} Color={pair['color_sim']:.4f}"
            )
            draw.text((margin + 4, y + 4), hdr1, fill=tag_col, font=font_hdr)
            draw.text((margin + 4, y + 24), hdr2, fill=(30, 41, 59), font=font_txt)

            img_y = y + row_hdr_h + 2
            for side, pk, ck, x0 in [("A", "path_a", "caption_a", margin), ("B", "path_b", "caption_b", margin + cell_w + gap)]:
                draw.rectangle([x0, img_y, x0 + cell_w - 2, img_y + cell_h - 2], fill=(248, 250, 252), outline=(226, 232, 240))
                try:
                    rgb, _, _ = load_rgb_clean(Path(pair[pk]))
                    thumb = fit_image(rgb, cell_w - 8, cell_h - 8)
                    canvas.paste(thumb, (x0 + (cell_w - thumb.width) // 2, img_y + (cell_h - thumb.height) // 2))
                except Exception as exc:
                    draw.text((x0 + 10, img_y + 10), f"ERR: {exc}", fill=(200, 0, 0), font=font_txt)
                draw.text((x0 + 4, img_y + cell_h + 2), f"{side}: {shorten(pair.get(ck) or '(无图注)', 52)}", fill=(71, 85, 105), font=font_txt)

            y += row_h + 8

        out_path = out_dir / f"{prefix}_sheet_{s_idx + 1:02d}.png"
        canvas.save(out_path, optimize=True)
        sheet_files.append(str(out_path))
        print(f"  Saved contact sheet: {out_path.name} ({len(chunk)} pairs)")
    return sheet_files


def do_extract(args):
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    work_dir = Path(args.work_dir).resolve()
    review_dir = work_dir / "img_review"
    review_dir.mkdir(parents=True, exist_ok=True)
    for old_png in review_dir.glob("*_sheet_*.png"):
        old_png.unlink()

    same_set = set(manifest["relations"].get("same_group_pairs", []))
    cross_inst_set = set(manifest["relations"].get("cross_instructor_same_topic_pairs", []))
    unclassified_set = set(manifest["relations"].get("unclassified_pairs", []))

    records = []
    errors = []
    dhash_list, vhash_list, phash_list = [], [], []
    gflat_list, gunit_list, cunit_list = [], [], []

    print(f"Extracting fingerprints for {manifest['report_count']} reports, {manifest['total_images']} images...")
    for rep in manifest["reports"]:
        rid = rep["id"]
        short_id = rep["short_id"]
        captions = extract_captions(Path(rep["md_path"]))
        img_files = rep["image_files"]
        img_abs_list = rep.get("image_abs_paths")
        img_dir = Path(rep["images_dir"])

        for idx_f, rel_name in enumerate(img_files):
            fpath = Path(img_abs_list[idx_f]) if img_abs_list else (img_dir / rel_name)
            try:
                fp = compute_fingerprint(fpath)
            except Exception as exc:
                errors.append({"report_id": rid, "short_id": short_id, "file": rel_name, "path": str(fpath), "error": str(exc)})
                continue
            cap = captions.get(rel_name) or captions.get(os.path.basename(rel_name)) or ""
            records.append({
                "idx": len(records),
                "report_id": rid,
                "short_id": short_id,
                "file": rel_name,
                "path": str(fpath),
                "md5": fp["md5"],
                "file_size": fp["file_size"],
                "format": fp["format"],
                "width": fp["width"],
                "height": fp["height"],
                "size": f"{fp['width']}x{fp['height']}",
                "dhash_hex": fp["dhash_hex"],
                "vhash_hex": fp["vhash_hex"],
                "phash_hex": fp["phash_hex"],
                "caption": cap,
            })
            dhash_list.append(fp["dhash_bits"])
            vhash_list.append(fp["vhash_bits"])
            phash_list.append(fp["phash_bits"])
            gflat_list.append(fp["g_flat"])
            gunit_list.append(fp["g_unit"])
            cunit_list.append(fp["c_unit"])

    if errors:
        print(f"ERROR: {len(errors)} unreadable image(s) detected: {errors[:5]}", file=sys.stderr)
        sys.exit(2)

    n = len(records)
    tier1_cross, tier2_cross, tier3_cross, within_cands = [], [], [], []
    if n >= 2:
        dhash_mat = np.vstack(dhash_list)
        vhash_mat = np.vstack(vhash_list)
        phash_mat = np.vstack(phash_list)
        gflat_mat = np.vstack(gflat_list)
        gunit_mat = np.vstack(gunit_list)
        cunit_mat = np.vstack(cunit_list)

        ncc_mat = gunit_mat @ gunit_mat.T
        col_mat = cunit_mat @ cunit_mat.T

        def hamming_mat(bits_u8: np.ndarray) -> np.ndarray:
            bf = bits_u8.astype(np.float32)
            sums = bf.sum(axis=1, keepdims=True)
            return np.rint(sums + sums.T - 2.0 * (bf @ bf.T)).astype(np.int32)

        d_mat = hamming_mat(dhash_mat)
        v_mat = hamming_mat(vhash_mat)
        p_mat = hamming_mat(phash_mat)

        for i in range(n):
            ri = records[i]
            for j in range(i + 1, n):
                rj = records[j]
                exact = ri["md5"] == rj["md5"]
                dh = int(d_mat[i, j])
                vh = int(v_mat[i, j])
                ph = int(p_mat[i, j])
                ncc = float(ncc_mat[i, j])
                col = float(col_mat[i, j])
                sig = pair_sig(ri["short_id"], ri["file"], rj["short_id"], rj["file"])

                if ri["report_id"] == rj["report_id"]:
                    if exact or dh <= args.dhash_within or ph <= args.phash_within or ncc >= args.ncc_within:
                        mae = float(np.mean(np.abs(gflat_mat[i] - gflat_mat[j])))
                        within_cands.append({
                            "id_a": ri["report_id"], "id_b": rj["report_id"],
                            "short_a": ri["short_id"], "short_b": rj["short_id"],
                            "file_a": ri["file"], "file_b": rj["file"],
                            "path_a": ri["path"], "path_b": rj["path"],
                            "signature": sig,
                            "relation_type": "within_report",
                            "tier": "exact_md5" if exact else "visual",
                            "exact_md5": exact,
                            "format_a": ri["format"], "format_b": rj["format"],
                            "size_a": ri["size"], "size_b": rj["size"],
                            "dhash": dh, "vhash": vh, "phash": ph,
                            "ncc": round(ncc, 5), "mae": round(mae, 5), "color_sim": round(col, 5),
                            "caption_a": ri["caption"], "caption_b": rj["caption"],
                        })
                    continue

                rel = get_rel_type(ri["report_id"], rj["report_id"], same_set, cross_inst_set, unclassified_set)
                base_entry = {
                    "id_a": ri["report_id"], "id_b": rj["report_id"],
                    "short_a": ri["short_id"], "short_b": rj["short_id"],
                    "file_a": ri["file"], "file_b": rj["file"],
                    "path_a": ri["path"], "path_b": rj["path"],
                    "signature": sig,
                    "relation_type": rel,
                    "exact_md5": exact,
                    "format_a": ri["format"], "format_b": rj["format"],
                    "size_a": ri["size"], "size_b": rj["size"],
                    "dhash": dh, "vhash": vh, "phash": ph,
                    "ncc": round(ncc, 5), "color_sim": round(col, 5),
                    "caption_a": ri["caption"], "caption_b": rj["caption"],
                }
                if exact:
                    base_entry["tier"] = "tier1_exact_md5"
                    base_entry["mae"] = round(float(np.mean(np.abs(gflat_mat[i] - gflat_mat[j]))), 5)
                    tier1_cross.append(base_entry)
                elif dh <= args.dhash_t2 and ph <= args.phash_t2 and ncc >= args.ncc_t2:
                    base_entry["tier"] = "tier2_strong_visual"
                    base_entry["mae"] = round(float(np.mean(np.abs(gflat_mat[i] - gflat_mat[j]))), 5)
                    tier2_cross.append(base_entry)
                elif dh <= args.dhash_t3 or ph <= args.phash_t3 or ncc >= args.ncc_t3:
                    base_entry["tier"] = "tier3_borderline_visual"
                    base_entry["mae"] = round(float(np.mean(np.abs(gflat_mat[i] - gflat_mat[j]))), 5)
                    tier3_cross.append(base_entry)

    # Deterministic canonical sort before assigning review IDs
    tier2_cross.sort(key=lambda x: (x["dhash"], x["phash"], -x["ncc"], x["id_a"], x["id_b"], x["file_a"], x["file_b"]))
    tier3_cross.sort(key=lambda x: (0 if x["relation_type"] != "cross_topic" else 1, x["dhash"], x["phash"], -x["ncc"], x["id_a"], x["id_b"], x["file_a"], x["file_b"]))
    within_cands.sort(key=lambda x: (x["id_a"], 0 if x["exact_md5"] else 1, x["dhash"], x["phash"], -x["ncc"], x["file_a"], x["file_b"]))

    for idx, c in enumerate(tier2_cross, 1):
        c["review_id"] = f"T2-{idx:03d}"
    for idx, c in enumerate(tier3_cross, 1):
        c["review_id"] = f"T3-{idx:03d}"
    for idx, c in enumerate(within_cands, 1):
        c["review_id"] = f"W-{idx:03d}"

    t2_sheets = render_contact_sheets(tier2_cross, "tier2", review_dir, per_sheet=8)
    t3_sheets = render_contact_sheets(tier3_cross, "tier3", review_dir, per_sheet=8)
    w_sheets = render_contact_sheets(within_cands, "within", review_dir, per_sheet=8)

    candidates = {
        "thresholds": {
            "tier1_exact_md5": "md5 == md5",
            "tier2_strong_visual": f"dHash <= {args.dhash_t2} AND pHash <= {args.phash_t2} AND NCC >= {args.ncc_t2}",
            "tier3_borderline_visual": f"dHash <= {args.dhash_t3} OR pHash <= {args.phash_t3} OR NCC >= {args.ncc_t3}",
            "within_report_candidate": f"md5 == md5 OR dHash <= {args.dhash_within} OR pHash <= {args.phash_within} OR NCC >= {args.ncc_within}",
        },
        "total_images": n,
        "total_pairs_compared": n * (n - 1) // 2,
        "tier1_exact_md5": tier1_cross,
        "tier2_strong_visual": tier2_cross,
        "tier3_borderline_visual": tier3_cross,
        "within_candidates": within_cands,
        "contact_sheets": {
            "tier2": t2_sheets,
            "tier3": t3_sheets,
            "within": w_sheets,
        },
    }
    cands_path = work_dir / "image_candidates.json"
    cands_path.write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")

    # Skeleton template requiring explicit verdict for every candidate
    template = {
        "_instructions": (
            "MANDATORY VISUAL REVIEW: Inspect every contact sheet in img_review/ with a multimodal AI. "
            "Replace every 'PENDING' verdict with: "
            "tier2/tier3 -> 'confirmed_visual_dup' or 'rejected_false_positive'; "
            "within -> 'confirmed_within_dup' or 'sequential_distinct'."
        ),
        "tier2": {
            c["review_id"]: {"signature": c["signature"], "verdict": "PENDING", "category": "", "note": ""}
            for c in tier2_cross
        },
        "tier3": {
            c["review_id"]: {"signature": c["signature"], "verdict": "PENDING", "category": "", "note": ""}
            for c in tier3_cross
        },
        "within": {
            c["review_id"]: {"signature": c["signature"], "verdict": "PENDING", "category": "", "note": ""}
            for c in within_cands
        },
    }
    tpl_path = work_dir / "decisions_template.json"
    tpl_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Candidates written: {cands_path}")
    print(f"Decisions template: {tpl_path}")
    print(
        f"Summary -> Total images: {n} | Tier 1 (MD5): {len(tier1_cross)} | "
        f"Tier 2 (review required): {len(tier2_cross)} | "
        f"Tier 3 (review required): {len(tier3_cross)} | "
        f"Within (review required): {len(within_cands)}"
    )
    if tier2_cross or tier3_cross or within_cands:
        print(f"NEXT STEP: Inspect ALL contact sheets in {review_dir} using a multimodal AI, fill verdicts into decisions.json, then run --stage finalize.")
    else:
        print("No Tier 2 / Tier 3 / within-report visual candidates found. You may pass decisions_template.json directly to --stage finalize.")


def build_decision_lookup(dec_section: dict, cand_list: List[dict]) -> Dict[str, dict]:
    """Allow matching by review_id OR by stable signature."""
    by_key: Dict[str, dict] = {}
    if not isinstance(dec_section, dict):
        return by_key
    for k, v in dec_section.items():
        if not isinstance(v, dict):
            continue
        by_key[k] = v
        if v.get("signature"):
            by_key[v["signature"]] = v
    return by_key


def do_finalize(args):
    work_dir = Path(args.work_dir).resolve()
    cands_path = work_dir / "image_candidates.json"
    if not cands_path.is_file():
        print(f"ERROR: Missing {cands_path}. Run --stage extract first.", file=sys.stderr)
        sys.exit(2)

    dec_path = Path(args.decisions).resolve()
    if not dec_path.is_file():
        print(
            f"ERROR: Mandatory visual review not completed. Missing decisions file: {dec_path}\n"
            f"Inspect ALL contact sheets in {work_dir / 'img_review'} with a multimodal AI and provide decisions.json.",
            file=sys.stderr,
        )
        sys.exit(2)

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    candidates = json.loads(cands_path.read_text(encoding="utf-8"))
    decisions = json.loads(dec_path.read_text(encoding="utf-8"))

    # Also support signature-only flat mapping file if provided
    sig_override = decisions.get("by_signature", {}) if isinstance(decisions, dict) else {}

    def resolve_and_validate(section_name: str, cand_list: List[dict], valid_verdicts: set):
        sec = decisions.get(section_name, {}) if isinstance(decisions, dict) else {}
        lookup = build_decision_lookup(sec, cand_list)
        # Allow matching against review_id or signature from sig_override
        resolved = []
        missing_or_pending = []
        invalid_verdicts = []
        for c in cand_list:
            rid = c["review_id"]
            sig = c["signature"]
            entry = lookup.get(sig) or lookup.get(rid) or sig_override.get(sig)
            if not entry:
                missing_or_pending.append(f"{section_name}:{rid} ({sig}) [MISSING]")
                continue
            verdict = str(entry.get("verdict", "")).strip()
            if not verdict or verdict.upper() == "PENDING":
                missing_or_pending.append(f"{section_name}:{rid} ({sig}) [PENDING]")
                continue
            if verdict not in valid_verdicts:
                invalid_verdicts.append(f"{section_name}:{rid} -> '{verdict}' (expected {sorted(valid_verdicts)})")
                continue
            resolved.append((c, verdict, entry.get("category", ""), entry.get("note", "")))
        return resolved, missing_or_pending, invalid_verdicts

    t2_res, t2_miss, t2_inv = resolve_and_validate("tier2", candidates["tier2_strong_visual"], VALID_CROSS_VERDICTS)
    t3_res, t3_miss, t3_inv = resolve_and_validate("tier3", candidates["tier3_borderline_visual"], VALID_CROSS_VERDICTS)
    w_res, w_miss, w_inv = resolve_and_validate("within", candidates["within_candidates"], VALID_WITHIN_VERDICTS)

    all_miss = t2_miss + t3_miss + w_miss
    all_inv = t2_inv + t3_inv + w_inv
    if all_miss or all_inv:
        print("ERROR: Mandatory visual review gate FAILED. Cannot finalize image_results.json.", file=sys.stderr)
        if all_miss:
            print(f"  Missing/PENDING verdicts ({len(all_miss)}):", file=sys.stderr)
            for item in all_miss[:25]:
                print(f"    - {item}", file=sys.stderr)
            if len(all_miss) > 25:
                print(f"    ... and {len(all_miss) - 25} more.", file=sys.stderr)
        if all_inv:
            print(f"  Invalid verdicts ({len(all_inv)}):", file=sys.stderr)
            for item in all_inv[:15]:
                print(f"    - {item}", file=sys.stderr)
        sys.exit(2)

    # Aggregate confirmed matches
    confirmed_matches: List[dict] = []
    rejected_cross: List[dict] = []
    rejected_by_cat: Counter = Counter()

    for c in candidates["tier1_exact_md5"]:
        confirmed_matches.append({
            "id_a": c["id_a"], "id_b": c["id_b"],
            "short_a": c["short_a"], "short_b": c["short_b"],
            "relation_type": c["relation_type"],
            "file_a": c["file_a"], "file_b": c["file_b"],
            "match_type": "exact_md5", "tier": "tier1_exact_md5",
            "format_a": c["format_a"], "format_b": c["format_b"],
            "size_a": c["size_a"], "size_b": c["size_b"],
            "dhash": c["dhash"], "phash": c["phash"],
            "ncc": c["ncc"], "color_sim": c["color_sim"],
            "caption_a": c["caption_a"], "caption_b": c["caption_b"],
            "note": "MD5字节完全一致",
        })

    t2_conf = t2_rej = 0
    for c, verdict, cat, note in t2_res:
        if verdict == "confirmed_visual_dup":
            t2_conf += 1
            confirmed_matches.append({
                "id_a": c["id_a"], "id_b": c["id_b"],
                "short_a": c["short_a"], "short_b": c["short_b"],
                "relation_type": c["relation_type"],
                "file_a": c["file_a"], "file_b": c["file_b"],
                "match_type": "confirmed_visual_dup", "tier": "tier2_strong_visual",
                "format_a": c["format_a"], "format_b": c["format_b"],
                "size_a": c["size_a"], "size_b": c["size_b"],
                "dhash": c["dhash"], "phash": c["phash"],
                "ncc": c["ncc"], "color_sim": c["color_sim"],
                "caption_a": c["caption_a"], "caption_b": c["caption_b"],
                "note": note,
            })
        else:
            t2_rej += 1
            c_label = cat or "Tier2视觉复核剔除"
            rejected_by_cat[c_label] += 1
            rejected_cross.append({
                "review_id": c["review_id"], "tier": "tier2_strong_visual",
                "pair": f"{c['short_a']}:{c['file_a']} vs {c['short_b']}:{c['file_b']}",
                "relation_type": c["relation_type"], "dhash": c["dhash"], "phash": c["phash"],
                "ncc": c["ncc"], "color_sim": c["color_sim"], "category": c_label, "note": note,
            })

    t3_conf = t3_rej = 0
    for c, verdict, cat, note in t3_res:
        if verdict == "confirmed_visual_dup":
            t3_conf += 1
            confirmed_matches.append({
                "id_a": c["id_a"], "id_b": c["id_b"],
                "short_a": c["short_a"], "short_b": c["short_b"],
                "relation_type": c["relation_type"],
                "file_a": c["file_a"], "file_b": c["file_b"],
                "match_type": "confirmed_visual_dup", "tier": "tier3_borderline_visual",
                "format_a": c["format_a"], "format_b": c["format_b"],
                "size_a": c["size_a"], "size_b": c["size_b"],
                "dhash": c["dhash"], "phash": c["phash"],
                "ncc": c["ncc"], "color_sim": c["color_sim"],
                "caption_a": c["caption_a"], "caption_b": c["caption_b"],
                "note": note,
            })
        else:
            t3_rej += 1
            c_label = cat or "视觉复核剔除"
            rejected_by_cat[c_label] += 1
            rejected_cross.append({
                "review_id": c["review_id"], "tier": "tier3_borderline_visual",
                "pair": f"{c['short_a']}:{c['file_a']} vs {c['short_b']}:{c['file_b']}",
                "relation_type": c["relation_type"], "dhash": c["dhash"], "phash": c["phash"],
                "ncc": c["ncc"], "color_sim": c["color_sim"], "category": c_label, "note": note,
            })

    within_confirmed_by_rep: Dict[int, List[dict]] = defaultdict(list)
    w_conf = w_rej = 0
    for c, verdict, cat, note in w_res:
        if verdict == "confirmed_within_dup":
            w_conf += 1
            within_confirmed_by_rep[c["id_a"]].append({
                "review_id": c["review_id"],
                "file_a": c["file_a"], "file_b": c["file_b"],
                "match_type": "exact_md5" if c["exact_md5"] else "confirmed_visual_dup",
                "format_a": c["format_a"], "format_b": c["format_b"],
                "size_a": c["size_a"], "size_b": c["size_b"],
                "dhash": c["dhash"], "phash": c["phash"],
                "ncc": c["ncc"], "color_sim": c["color_sim"],
                "caption_a": c["caption_a"], "caption_b": c["caption_b"],
                "note": note,
            })
        else:
            w_rej += 1

    # Pairwise aggregation
    pair_map: Dict[Tuple[int, int], List[dict]] = defaultdict(list)
    for m in confirmed_matches:
        pk = (min(m["id_a"], m["id_b"]), max(m["id_a"], m["id_b"]))
        pair_map[pk].append(m)

    rep_by_id = {r["id"]: r for r in manifest["reports"]}
    pairs_out = []
    for (a, b), matches in pair_map.items():
        ra, rb = rep_by_id[a], rep_by_id[b]
        files_a = set()
        files_b = set()
        exact_cnt = visual_cnt = 0
        for m in matches:
            if m["id_a"] == a:
                files_a.add(m["file_a"])
                files_b.add(m["file_b"])
            else:
                files_a.add(m["file_b"])
                files_b.add(m["file_a"])
            if m["match_type"] == "exact_md5":
                exact_cnt += 1
            else:
                visual_cnt += 1
        pairs_out.append({
            "id_a": a, "id_b": b,
            "short_a": ra["short_id"], "short_b": rb["short_id"],
            "relation_type": matches[0]["relation_type"],
            "exact_count": exact_cnt,
            "visual_count": visual_cnt,
            "dup_files_a": len(files_a),
            "dup_files_b": len(files_b),
            "ratio_a": round(len(files_a) / ra["image_count"], 6) if ra["image_count"] else 0.0,
            "ratio_b": round(len(files_b) / rb["image_count"], 6) if rb["image_count"] else 0.0,
            "matches": sorted(matches, key=lambda x: (0 if x["match_type"] == "exact_md5" else 1, x["file_a"], x["file_b"])),
        })
    pairs_out.sort(key=lambda p: (-max(p["ratio_a"], p["ratio_b"]), -(p["exact_count"] + p["visual_count"]), p["id_a"], p["id_b"]))

    # Per-report deduplicated union stats
    per_report: Dict[str, dict] = {}
    for rep in manifest["reports"]:
        rid = rep["id"]
        total_imgs = rep["image_count"]
        exact_files = set()
        visual_files = set()
        by_src_exact: Dict[str, set] = defaultdict(set)
        by_src_visual: Dict[str, set] = defaultdict(set)
        peer_exact: Dict[int, set] = defaultdict(set)
        peer_visual: Dict[int, set] = defaultdict(set)
        peer_rel: Dict[int, str] = {}

        for m in confirmed_matches:
            if m["id_a"] == rid:
                my_f, peer_id = m["file_a"], m["id_b"]
            elif m["id_b"] == rid:
                my_f, peer_id = m["file_b"], m["id_a"]
            else:
                continue
            rel = m["relation_type"]
            peer_rel[peer_id] = rel
            if m["match_type"] == "exact_md5":
                exact_files.add(my_f)
                by_src_exact[rel].add(my_f)
                peer_exact[peer_id].add(my_f)
            else:
                visual_files.add(my_f)
                by_src_visual[rel].add(my_f)
                peer_visual[peer_id].add(my_f)

        visual_only_files = visual_files - exact_files
        total_dup = len(exact_files) + len(visual_only_files)

        src_summary = {}
        src_union_sum = 0
        for sk in ("same_group", "cross_instructor_same_topic", "cross_topic", "unclassified"):
            ef = by_src_exact[sk]
            vf_only = by_src_visual[sk] - ef
            cnt = len(ef) + len(vf_only)
            src_union_sum += cnt
            if sk != "unclassified" or cnt > 0:
                src_summary[sk] = {
                    "dup_images": cnt,
                    "exact_images": len(ef),
                    "visual_only_images": len(vf_only),
                    "ratio": round(cnt / total_imgs, 6) if total_imgs else 0.0,
                }

        top_peers = []
        for pid in set(peer_exact.keys()) | set(peer_visual.keys()):
            ef = peer_exact[pid]
            vf_only = peer_visual[pid] - ef
            cnt = len(ef) + len(vf_only)
            top_peers.append({
                "peer_id": pid,
                "peer_short": rep_by_id[pid]["short_id"],
                "relation_type": peer_rel[pid],
                "dup_images": cnt,
                "exact_images": len(ef),
                "visual_only_images": len(vf_only),
                "ratio": round(cnt / total_imgs, 6) if total_imgs else 0.0,
            })
        top_peers.sort(key=lambda x: (-x["dup_images"], -x["exact_images"], x["peer_id"]))

        per_report[str(rid)] = {
            "short_id": rep["short_id"],
            "total_images": total_imgs,
            "exact_dup_images": len(exact_files),
            "visual_dup_only_images": len(visual_only_files),
            "total_dup_images": total_dup,
            "image_exact_ratio": round(len(exact_files) / total_imgs, 6) if total_imgs else 0.0,
            "image_total_ratio": round(total_dup / total_imgs, 6) if total_imgs else 0.0,
            "exact_dup_files": sorted(exact_files),
            "visual_dup_only_files": sorted(visual_only_files),
            "image_dup_by_source": src_summary,
            "has_cross_source_overlap": src_union_sum > total_dup,
            "top_image_sources": top_peers,
            "within_report_dups": within_confirmed_by_rep.get(rid, []),
        }

    total_exact_rep = sum(per_report[str(r["id"])]["exact_dup_images"] for r in manifest["reports"])
    total_vis_only_rep = sum(per_report[str(r["id"])]["visual_dup_only_images"] for r in manifest["reports"])
    out_data = {
        "config": {
            "visual_review_verified": True,
            "total_reports": len(manifest["reports"]),
            "total_images": candidates["total_images"],
            "total_pairs_compared": candidates["total_pairs_compared"],
            "thresholds": candidates["thresholds"],
            "review_counts": {
                "tier1_exact_md5_pairs": len(candidates["tier1_exact_md5"]),
                "tier2_reviewed": len(t2_res),
                "tier2_confirmed": t2_conf,
                "tier2_rejected": t2_rej,
                "tier3_reviewed": len(t3_res),
                "tier3_confirmed": t3_conf,
                "tier3_rejected": t3_rej,
                "total_cross_confirmed_match_pairs": len(confirmed_matches),
                "total_cross_exact_match_pairs": len(candidates["tier1_exact_md5"]),
                "total_cross_visual_match_pairs": t2_conf + t3_conf,
                "within_reviewed": len(w_res),
                "within_confirmed": w_conf,
                "within_rejected": w_rej,
            },
        },
        "global_summary": {
            "total_exact_dup_images_sum": total_exact_rep,
            "total_visual_only_dup_images_sum": total_vis_only_rep,
            "total_dup_images_sum": total_exact_rep + total_vis_only_rep,
            "total_report_pairs_with_dup_images": len(pairs_out),
        },
        "per_report": per_report,
        "pairs": pairs_out,
        "rejected_borderline_summary": {
            "total_rejected_cross_candidates": len(rejected_cross),
            "tier2_rejected_count": t2_rej,
            "tier3_rejected_count": t3_rej,
            "by_category": dict(rejected_by_cat),
            "representative_rejected": rejected_cross[:20],
        },
    }

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out_data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"Image results finalized: {out_path} "
        f"(confirmed cross={len(confirmed_matches)} [exact={len(candidates['tier1_exact_md5'])}, visual={t2_conf+t3_conf}], "
        f"rejected={len(rejected_cross)}, within_confirmed={w_conf})"
    )


def main():
    parser = argparse.ArgumentParser(description="Two-stage image duplication detector with mandatory visual review gate.")
    parser.add_argument("--stage", required=True, choices=["extract", "finalize"])
    parser.add_argument("--manifest", required=True, help="Path to manifest.json")
    parser.add_argument("--work-dir", required=True, help="Working dir for candidates, contact sheets, and template")
    parser.add_argument("--decisions", default=None, help="Path to completed visual review decisions.json (required for finalize)")
    parser.add_argument("--out", default=None, help="Output image_results.json path (required for finalize)")
    parser.add_argument("--dhash-t2", type=int, default=6)
    parser.add_argument("--phash-t2", type=int, default=8)
    parser.add_argument("--ncc-t2", type=float, default=0.92)
    parser.add_argument("--dhash-t3", type=int, default=12)
    parser.add_argument("--phash-t3", type=int, default=12)
    parser.add_argument("--ncc-t3", type=float, default=0.85)
    parser.add_argument("--dhash-within", type=int, default=8)
    parser.add_argument("--phash-within", type=int, default=8)
    parser.add_argument("--ncc-within", type=float, default=0.90)
    args = parser.parse_args()

    if args.stage == "extract":
        do_extract(args)
    else:
        if not args.decisions or not args.out:
            print("ERROR: --decisions and --out are required for --stage finalize.", file=sys.stderr)
            sys.exit(2)
        do_finalize(args)


if __name__ == "__main__":
    main()
