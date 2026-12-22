#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Generalized text duplication analysis for Markdown reports.

Metrics:
1) Strict verbatim N-gram duplication (default N=13 cleaned chars, deduplicated union mask)
2) Sentence/paragraph char 2-gram + 3-gram sublinear TF-IDF cosine similarity (reference column)

Includes nested-bracket Markdown image stripping so alt-text footnotes like ![fig^[1]^](images/fig01.png)
never leak image paths into the cleaned character stream.
"""
import argparse
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Set, Tuple

import numpy as np

DROP_PUNCT = set(
    "，。、；：！？（）()[]【】“”\"'‘’《》·—–-_|/\\,:;.!?`~#*^"
    "\u3000\t\r\n \ufeff\u200b\u00a0"
)

RE_YAML = re.compile(r"^---\r?\n.*?\r?\n---\r?\n", re.DOTALL)
RE_REFS = re.compile(r"\n#+\s*参考文献[\s\S]*$")
# Supports nested brackets inside image alt text (e.g. footnotes ^[1]^)
RE_IMG = re.compile(r"!\[(?:\\.|[^\[\]]|\[[^\]]*\])*\]\([^\)]*\)")
RE_TABLE_SEP = re.compile(r"^\s*\|?[\s:\-]+\|[\s:\-\|]*$")
RE_FOOTNOTE = re.compile(r"\^\[\d+(?:[,\-]\d+)*\]\^")
RE_URL = re.compile(r"https?://\S+")
RE_HTML = re.compile(r"<[^>]+>")
RE_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
RE_FENCE = re.compile(r"^\s*```.*$")
RE_LIST_PREFIX = re.compile(r"^\s*[-*+]\s+")
RE_BLOCKQUOTE_PREFIX = re.compile(r"^\s*(?:>\s*)+")
RE_CAPTION_PREFIX = re.compile(r"^:\s+")
RE_BOLD_ITALIC = re.compile(r"\*\*|__")

LATEX_NOISE_PATTERNS = [
    (re.compile(r"\$\$"), ""),
    (re.compile(r"\$"), ""),
    (re.compile(r"\\operatorname\{"), ""),
    (re.compile(r"\\mathrm\{"), ""),
    (re.compile(r"\\mathbf\{"), ""),
    (re.compile(r"\\boldsymbol\{"), ""),
    (re.compile(r"\\text\{"), ""),
    (re.compile(r"\\left"), ""),
    (re.compile(r"\\right"), ""),
    (re.compile(r"\\displaystyle"), ""),
    (re.compile(r"\\qquad"), ""),
    (re.compile(r"\\quad"), ""),
    (re.compile(r"\\[,;!]"), ""),
    (re.compile(r"\\\\"), ""),
    (re.compile(r"[{}]"), ""),
]

RE_SENT_SPLIT = re.compile(r"(?<=[。！？；])")
RE_MATH_DISPLAY = re.compile(r"\$\$[\s\S]*?\$\$")


@dataclass
class DocData:
    doc_id: int
    short_id: str
    md_path: str
    raw_lines: List[str]
    line_sections: List[str]
    clean_chars: str
    char_to_meta: List[Tuple[int, str, int]]
    stripped_after_refs: List[str]
    units: List[dict]


def relation_key(a: int, b: int) -> str:
    return f"{min(a, b)}-{max(a, b)}"


def classify_relation(
    a: int,
    b: int,
    same_group_set: Set[str],
    cross_inst_set: Set[str],
    unclassified_set: Set[str],
) -> Tuple[str, str]:
    k = relation_key(a, b)
    if k in same_group_set:
        return "同题同组", "same_group"
    if k in cross_inst_set:
        return "跨导师同名题", "cross_instructor_same_topic"
    if k in unclassified_set:
        return "全量比对", "unclassified"
    return "完全跨题", "cross_topic"


def strip_latex_noise(s: str) -> str:
    for pat, repl in LATEX_NOISE_PATTERNS:
        s = pat.sub(repl, s)
    return s


def is_clean_keep(ch: str) -> bool:
    if ch in DROP_PUNCT or ch.isspace():
        return False
    code = ord(ch)
    # CJK Unified Ideographs + Extension A
    if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
        return True
    # ASCII alphanumeric
    if ch.isascii() and ch.isalnum():
        return True
    # Core math/unit symbols
    if ch in "+=<>≤≥≈±×÷μµΩ°℃%∝∞∑√πθωφλταβγδεηρσΔΦΨ≠∈∉⊂⊃∪∩→←↔⇒⇔":
        return True
    # Greek letters unicode block
    if 0x0370 <= code <= 0x03FF:
        return True
    return False


def clean_string_simple(s: str) -> str:
    s = RE_IMG.sub("", s)
    s = RE_FOOTNOTE.sub("", s)
    s = RE_URL.sub("", s)
    s = RE_HTML.sub("", s)
    s = RE_BOLD_ITALIC.sub("", s)
    s = s.replace("|", "")
    s = strip_latex_noise(s)
    return "".join(ch.lower() for ch in s if is_clean_keep(ch))


def mask_span_replace(text: str, pat: re.Pattern) -> str:
    return pat.sub(lambda m: " " * (m.end() - m.start()), text)


def parse_document(rep: dict, min_unit_chars: int = 30) -> DocData:
    doc_id = rep["id"]
    short_id = rep["short_id"]
    md_path = rep["md_path"]
    raw = Path(md_path).read_text(encoding="utf-8", errors="replace")

    body = RE_YAML.sub("", raw, count=1)

    stripped_after_refs: List[str] = []
    m_ref = RE_REFS.search(body)
    if m_ref:
        tail = body[m_ref.start():]
        for line in tail.splitlines():
            mh = RE_HEADING.match(line.strip())
            if mh:
                ht = mh.group(2).strip()
                if "参考文献" not in ht:
                    stripped_after_refs.append(ht)
        body = body[:m_ref.start()]

    raw_lines = body.splitlines()
    heading_stack: List[str] = []
    line_sections: List[str] = []

    clean_chars_list: List[str] = []
    char_to_meta: List[Tuple[int, str, int]] = []

    in_code_block = False
    in_display_math = False
    para_buf: List[Tuple[int, str, str, List[int]]] = []
    units: List[dict] = []

    def current_section() -> str:
        parts = [p for p in heading_stack if p]
        return " > ".join(parts) if parts else "（正文前导）"

    def flush_para():
        nonlocal para_buf
        if not para_buf:
            return
        joined_lines = []
        all_cidx: List[int] = []
        line_start = para_buf[0][0]
        line_end = para_buf[-1][0]
        sec = para_buf[0][2]
        for _, ptxt, _, cidxs in para_buf:
            joined_lines.append(ptxt.strip())
            all_cidx.extend(cidxs)
        full_text = " ".join(x for x in joined_lines if x).strip()
        full_text = RE_MATH_DISPLAY.sub("", full_text).strip()
        para_buf = []
        if not full_text:
            return

        cleaned_full = clean_string_simple(full_text)
        if len(cleaned_full) < min_unit_chars:
            return

        def maybe_add_unit(txt: str, c_idxs: List[int]):
            txt = txt.strip()
            cl = clean_string_simple(txt)
            if len(cl) < min_unit_chars:
                return
            digit_cnt = sum(1 for c in cl if c.isdigit())
            if digit_cnt / len(cl) > 0.50:
                return
            units.append({
                "text": txt,
                "clean_text": cl,
                "clean_len": len(cl),
                "section": sec,
                "line_start": line_start,
                "line_end": line_end,
                "char_indices": c_idxs,
            })

        if len(cleaned_full) <= 220:
            maybe_add_unit(full_text, all_cidx)
        else:
            sents = [s.strip() for s in RE_SENT_SPLIT.split(full_text) if s.strip()]
            win_sents: List[str] = []
            win_clen = 0
            cursor = 0
            win_start_cursor = 0
            for s in sents:
                scl = len(clean_string_simple(s))
                if win_sents and win_clen + scl > 220:
                    maybe_add_unit("".join(win_sents), all_cidx[win_start_cursor:cursor])
                    win_sents = []
                    win_clen = 0
                    win_start_cursor = cursor
                win_sents.append(s)
                win_clen += scl
                cursor += scl
                if win_clen >= 120:
                    maybe_add_unit("".join(win_sents), all_cidx[win_start_cursor:cursor])
                    win_sents = []
                    win_clen = 0
                    win_start_cursor = cursor
            if win_sents:
                if win_clen < min_unit_chars and units and units[-1]["line_start"] == line_start:
                    prev = units[-1]
                    merged_txt = prev["text"] + "".join(win_sents)
                    merged_cl = clean_string_simple(merged_txt)
                    if len(merged_cl) <= 300:
                        prev["text"] = merged_txt
                        prev["clean_text"] = merged_cl
                        prev["clean_len"] = len(merged_cl)
                        prev["char_indices"] = prev["char_indices"] + all_cidx[win_start_cursor:cursor]
                    else:
                        maybe_add_unit("".join(win_sents), all_cidx[win_start_cursor:cursor])
                else:
                    maybe_add_unit("".join(win_sents), all_cidx[win_start_cursor:cursor])

    for i, line in enumerate(raw_lines):
        line_no = i + 1
        stripped = line.strip()

        if RE_FENCE.match(line):
            flush_para()
            in_code_block = not in_code_block
            line_sections.append(current_section())
            continue

        if not in_code_block:
            mh = RE_HEADING.match(stripped)
            if mh:
                flush_para()
                level = len(mh.group(1))
                title = RE_FOOTNOTE.sub("", mh.group(2)).strip()
                title = RE_BOLD_ITALIC.sub("", title).strip()
                while len(heading_stack) >= level:
                    heading_stack.pop()
                while len(heading_stack) < level - 1:
                    heading_stack.append("")
                heading_stack.append(title)
                line_sections.append(current_section())
                s_work = mask_span_replace(line, RE_FOOTNOTE)
                s_work = mask_span_replace(s_work, RE_URL)
                s_work = mask_span_replace(s_work, RE_HTML)
                lead_len = len(s_work) - len(s_work.lstrip(" "))
                m_h_lead = re.match(r"^\s*#+\s+", s_work)
                start_col = m_h_lead.end() if m_h_lead else lead_len
                for col in range(start_col, len(s_work)):
                    ch = s_work[col]
                    if is_clean_keep(ch):
                        clean_chars_list.append(ch.lower())
                        char_to_meta.append((line_no, current_section(), col))
                continue

        sec = current_section()
        line_sections.append(sec)

        if not in_code_block and RE_TABLE_SEP.match(line):
            flush_para()
            continue

        is_table_row = (not in_code_block) and stripped.startswith("|") and stripped.endswith("|")
        is_caption_line = (not in_code_block) and bool(RE_CAPTION_PREFIX.match(stripped))
        is_img_only_line = (not in_code_block) and bool(RE_IMG.fullmatch(stripped))

        was_in_display = in_display_math
        if not in_code_block and stripped.startswith("$$"):
            if stripped == "$$" or not stripped.endswith("$$") or len(stripped) == 2:
                in_display_math = not in_display_math
            line_is_display_math = True
        else:
            line_is_display_math = was_in_display
            if not in_code_block and stripped.endswith("$$") and was_in_display:
                in_display_math = False

        work = line
        if not in_code_block:
            work = mask_span_replace(work, RE_IMG)
            work = mask_span_replace(work, RE_FOOTNOTE)
            work = mask_span_replace(work, RE_URL)
            work = mask_span_replace(work, RE_HTML)
            work = mask_span_replace(work, RE_BOLD_ITALIC)
            work = mask_span_replace(work, RE_BLOCKQUOTE_PREFIX)
            work = mask_span_replace(work, RE_LIST_PREFIX)
            work = work.replace("|", " ")
            for pat, _ in LATEX_NOISE_PATTERNS:
                work = mask_span_replace(work, pat)
        else:
            work = mask_span_replace(work, RE_URL)

        line_cidx: List[int] = []
        for col, ch in enumerate(work):
            if is_clean_keep(ch):
                cidx = len(clean_chars_list)
                clean_chars_list.append(ch.lower())
                char_to_meta.append((line_no, sec, col))
                line_cidx.append(cidx)

        if not stripped:
            flush_para()
        elif in_code_block or line_is_display_math or is_table_row or is_caption_line or is_img_only_line:
            flush_para()
        else:
            ptxt = RE_IMG.sub("", line)
            ptxt = RE_FOOTNOTE.sub("", ptxt)
            ptxt = RE_URL.sub("", ptxt)
            ptxt = RE_HTML.sub("", ptxt)
            ptxt = RE_BLOCKQUOTE_PREFIX.sub("", ptxt)
            ptxt = RE_LIST_PREFIX.sub("", ptxt)
            ptxt = RE_BOLD_ITALIC.sub("", ptxt)
            ptxt = ptxt.strip()
            if ptxt:
                para_buf.append((line_no, ptxt, sec, line_cidx))

    flush_para()

    return DocData(
        doc_id=doc_id,
        short_id=short_id,
        md_path=md_path,
        raw_lines=raw_lines,
        line_sections=line_sections,
        clean_chars="".join(clean_chars_list),
        char_to_meta=char_to_meta,
        stripped_after_refs=stripped_after_refs,
        units=units,
    )


def render_raw_excerpt(doc: DocData, start_idx: int, end_idx: int) -> Tuple[str, str, int]:
    start_meta = doc.char_to_meta[start_idx]
    end_meta = doc.char_to_meta[end_idx]
    l_start, sec, c_start = start_meta
    l_end, _, c_end = end_meta

    if l_start == l_end:
        text = doc.raw_lines[l_start - 1][c_start:c_end + 1]
    else:
        parts = [doc.raw_lines[l_start - 1][c_start:]]
        for ln in range(l_start + 1, l_end):
            s = doc.raw_lines[ln - 1].strip()
            if s and not RE_TABLE_SEP.match(s) and not RE_FENCE.match(s):
                parts.append(s)
        parts.append(doc.raw_lines[l_end - 1][:c_end + 1])
        text = " ".join(p.strip() for p in parts if p.strip())

    text = RE_IMG.sub("", text)
    text = RE_FOOTNOTE.sub("", text)
    text = RE_URL.sub("", text)
    text = RE_HTML.sub("", text)
    text = RE_BOLD_ITALIC.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text, sec, l_start


def extract_spans_from_mask(mask: np.ndarray, min_len: int) -> List[Tuple[int, int]]:
    if mask.size == 0 or not mask.any():
        return []
    padded = np.empty(mask.size + 2, dtype=np.bool_)
    padded[0] = False
    padded[1:-1] = mask
    padded[-1] = False
    diff = np.diff(padded.astype(np.int8))
    starts = np.where(diff == 1)[0]
    ends = np.where(diff == -1)[0]
    return [(int(s), int(e - 1)) for s, e in zip(starts, ends) if (e - s) >= min_len]


def locate_in_doc_b(doc_a: DocData, doc_b: DocData, start_a: int, end_a: int, n: int) -> Tuple[str, str, int]:
    span_clean = doc_a.clean_chars[start_a:end_a + 1]
    pos = doc_b.clean_chars.find(span_clean)
    if pos != -1:
        return render_raw_excerpt(doc_b, pos, pos + len(span_clean) - 1)
    anchor_len = min(len(span_clean), max(n, 24))
    pos = doc_b.clean_chars.find(span_clean[:anchor_len])
    if pos != -1:
        e_pos = min(len(doc_b.clean_chars) - 1, pos + len(span_clean) - 1)
        return render_raw_excerpt(doc_b, pos, e_pos)
    pos = doc_b.clean_chars.find(span_clean[:n])
    if pos != -1:
        e_pos = min(len(doc_b.clean_chars) - 1, pos + len(span_clean) - 1)
        return render_raw_excerpt(doc_b, pos, e_pos)
    return span_clean[:120], "（未定位）", -1


def compute_verbatim(
    docs: List[DocData],
    same_group_set: Set[str],
    cross_inst_set: Set[str],
    unclassified_set: Set[str],
    n: int,
):
    inv: Dict[str, List[int]] = defaultdict(list)
    for d_idx, doc in enumerate(docs):
        s = doc.clean_chars
        L = len(s)
        seen_local: Set[str] = set()
        for k in range(max(0, L - n + 1)):
            g = s[k:k + n]
            if g not in seen_local:
                seen_local.add(g)
                inv[g].append(d_idx)

    shared_inv = {g: owners for g, owners in inv.items() if len(owners) > 1}
    num_docs = len(docs)
    doc_any_masks = [np.zeros(len(d.clean_chars), dtype=np.bool_) for d in docs]
    doc_src_masks = [
        {
            "same_group": np.zeros(len(d.clean_chars), dtype=np.bool_),
            "cross_instructor_same_topic": np.zeros(len(d.clean_chars), dtype=np.bool_),
            "cross_topic": np.zeros(len(d.clean_chars), dtype=np.bool_),
            "unclassified": np.zeros(len(d.clean_chars), dtype=np.bool_),
        }
        for d in docs
    ]
    pair_masks: Dict[Tuple[int, int], np.ndarray] = {}

    for d_idx, doc in enumerate(docs):
        s = doc.clean_chars
        L = len(s)
        any_m = doc_any_masks[d_idx]
        src_m = doc_src_masks[d_idx]
        my_id = doc.doc_id
        for k in range(max(0, L - n + 1)):
            g = s[k:k + n]
            owners = shared_inv.get(g)
            if not owners:
                continue
            any_m[k:k + n] = True
            for o_idx in owners:
                if o_idx == d_idx:
                    continue
                pm = pair_masks.get((d_idx, o_idx))
                if pm is None:
                    pm = np.zeros(L, dtype=np.bool_)
                    pair_masks[(d_idx, o_idx)] = pm
                pm[k:k + n] = True
                _, rkey = classify_relation(my_id, docs[o_idx].doc_id, same_group_set, cross_inst_set, unclassified_set)
                src_m[rkey][k:k + n] = True

    pair_verbatim_chars = np.zeros((num_docs, num_docs), dtype=np.int32)
    pair_verbatim_ratio = np.zeros((num_docs, num_docs), dtype=np.float64)
    for (i, j), pm in pair_masks.items():
        c = int(pm.sum())
        pair_verbatim_chars[i, j] = c
        L = len(docs[i].clean_chars)
        pair_verbatim_ratio[i, j] = c / L if L else 0.0

    return doc_any_masks, doc_src_masks, pair_masks, pair_verbatim_chars, pair_verbatim_ratio


def build_unit_tfidf(all_units: List[dict], num_reports: int) -> Tuple[np.ndarray, int]:
    num_units = len(all_units)
    if num_units < 2:
        return np.zeros((num_units, 0), dtype=np.float32), 0

    df: Counter = Counter()
    unit_tfs: List[Counter] = []
    for u in all_units:
        s = u["clean_text"]
        L = len(s)
        cnt: Counter = Counter()
        for k in range(max(0, L - 1)):
            cnt[s[k:k + 2]] += 1
        for k in range(max(0, L - 2)):
            cnt[s[k:k + 3]] += 1
        unit_tfs.append(cnt)
        for g in cnt:
            df[g] += 1

    min_df = 2
    vocab_keys = [g for g, c in df.items() if c >= min_df]
    vocab = {g: idx for idx, g in enumerate(vocab_keys)}
    vocab_size = len(vocab)
    if vocab_size == 0:
        return np.zeros((num_units, 0), dtype=np.float32), 0

    idf = np.empty(vocab_size, dtype=np.float32)
    for g, idx in vocab.items():
        idf[idx] = math.log((1.0 + num_units) / (1.0 + df[g])) + 1.0

    mat = np.zeros((num_units, vocab_size), dtype=np.float32)
    for u_idx, cnt in enumerate(unit_tfs):
        for g, tf in cnt.items():
            vi = vocab.get(g)
            if vi is not None:
                mat[u_idx, vi] = (1.0 + math.log(tf)) * idf[vi]

    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    mat /= norms
    return mat, vocab_size


def main():
    parser = argparse.ArgumentParser(description="Analyze text duplication across Markdown reports.")
    parser.add_argument("--manifest", required=True, help="Path to manifest.json")
    parser.add_argument("--out", required=True, help="Output text_results.json path")
    parser.add_argument("--ngram", type=int, default=13, help="Strict verbatim N-gram length (default: 13)")
    parser.add_argument("--paraphrase-threshold", type=float, default=0.65, help="TF-IDF cosine threshold (default: 0.65)")
    parser.add_argument("--min-unit-chars", type=int, default=30, help="Min cleaned chars per paraphrase unit (default: 30)")
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    reports = manifest["reports"]
    same_group_set = set(manifest["relations"].get("same_group_pairs", []))
    cross_inst_set = set(manifest["relations"].get("cross_instructor_same_topic_pairs", []))
    unclassified_set = set(manifest["relations"].get("unclassified_pairs", []))

    docs = [parse_document(r, min_unit_chars=args.min_unit_chars) for r in reports]
    num_docs = len(docs)
    total_clean_all = sum(len(d.clean_chars) for d in docs)
    print(f"Loaded {num_docs} reports. Total clean chars: {total_clean_all:,}")

    # Sanity check: ensure no image paths leaked into clean_chars
    leaked = []
    for d in docs:
        if "imagesfig" in d.clean_chars.lower():
            leaked.append(d.short_id)
    if leaked:
        print(f"WARNING: Potential image path leak in clean_chars: {leaked}")

    # Verbatim N-gram
    n = args.ngram
    doc_any_masks, doc_src_masks, pair_masks, pair_v_chars, pair_v_ratio = compute_verbatim(
        docs, same_group_set, cross_inst_set, unclassified_set, n
    )

    # Paraphrase TF-IDF
    all_units: List[dict] = []
    doc_unit_ranges: List[Tuple[int, int]] = []
    for d_idx, doc in enumerate(docs):
        start_u = len(all_units)
        any_m = doc_any_masks[d_idx]
        for u in doc.units:
            cidxs = u["char_indices"]
            v_hit = int(sum(1 for ci in cidxs if ci < any_m.size and any_m[ci]))
            u_out = dict(u)
            u_out["doc_idx"] = d_idx
            u_out["verbatim_internal_ratio"] = (v_hit / len(cidxs)) if cidxs else 0.0
            all_units.append(u_out)
        doc_unit_ranges.append((start_u, len(all_units)))

    mat, vocab_size = build_unit_tfidf(all_units, num_docs)
    num_units = len(all_units)
    threshold = args.paraphrase_threshold

    if vocab_size > 0 and num_units >= 2:
        sim = mat @ mat.T
        doc_ids_arr = np.array([u["doc_idx"] for u in all_units], dtype=np.int32)
        same_doc_mask = doc_ids_arr[:, None] == doc_ids_arr[None, :]
        sim[same_doc_mask] = -1.0
    else:
        sim = np.full((num_units, num_units), -1.0, dtype=np.float32)

    unit_max_sim = sim.max(axis=1) if num_units > 0 else np.zeros(0, dtype=np.float32)
    pair_para_all = np.zeros((num_docs, num_docs), dtype=np.float64)
    pair_para_nv = np.zeros((num_docs, num_docs), dtype=np.float64)
    pair_para_matches: Dict[Tuple[int, int], List[Tuple[float, int, int]]] = defaultdict(list)

    for d_idx in range(num_docs):
        su, eu = doc_unit_ranges[d_idx]
        doc_total_u_chars = sum(all_units[u]["clean_len"] for u in range(su, eu))
        if doc_total_u_chars == 0:
            continue
        for o_idx in range(num_docs):
            if o_idx == d_idx:
                continue
            osu, oeu = doc_unit_ranges[o_idx]
            if oeu <= osu:
                continue
            sub = sim[su:eu, osu:oeu]
            best_scores = sub.max(axis=1)
            best_js = sub.argmax(axis=1)
            hit_all_chars = 0
            hit_nv_chars = 0
            for local_u in range(eu - su):
                sc = float(best_scores[local_u])
                if sc >= threshold:
                    u_global = su + local_u
                    v_global = osu + int(best_js[local_u])
                    ulen = all_units[u_global]["clean_len"]
                    hit_all_chars += ulen
                    if all_units[u_global]["verbatim_internal_ratio"] < 0.50:
                        hit_nv_chars += ulen
                    pair_para_matches[(d_idx, o_idx)].append((sc, u_global, v_global))
            pair_para_all[d_idx, o_idx] = hit_all_chars / doc_total_u_chars
            pair_para_nv[d_idx, o_idx] = hit_nv_chars / doc_total_u_chars

    # Per-report results
    per_report: Dict[str, dict] = {}
    overlap_reports: List[str] = []
    for d_idx, doc in enumerate(docs):
        L = len(doc.clean_chars)
        v_chars = int(doc_any_masks[d_idx].sum())
        v_ratio = v_chars / L if L else 0.0

        src_summary = {}
        src_sum = 0
        for sk in ("same_group", "cross_instructor_same_topic", "cross_topic", "unclassified"):
            sc = int(doc_src_masks[d_idx][sk].sum())
            src_sum += sc
            if sk != "unclassified" or sc > 0:
                src_summary[sk] = {"chars": sc, "ratio": round(sc / L if L else 0.0, 6)}
        if src_sum > v_chars:
            overlap_reports.append(doc.short_id)

        su, eu = doc_unit_ranges[d_idx]
        total_u_chars = sum(all_units[u]["clean_len"] for u in range(su, eu))
        para_all_chars = sum(all_units[u]["clean_len"] for u in range(su, eu) if unit_max_sim[u] >= threshold)
        para_nv_chars = sum(
            all_units[u]["clean_len"] for u in range(su, eu)
            if unit_max_sim[u] >= threshold and all_units[u]["verbatim_internal_ratio"] < 0.50
        )

        ranked_sources = []
        for o_idx in range(num_docs):
            if o_idx == d_idx:
                continue
            vr = float(pair_v_ratio[d_idx, o_idx])
            pa = float(pair_para_all[d_idx, o_idx])
            pn = float(pair_para_nv[d_idx, o_idx])
            if vr > 0 or pa > 0:
                rel_cn, _ = classify_relation(doc.doc_id, docs[o_idx].doc_id, same_group_set, cross_inst_set, unclassified_set)
                ranked_sources.append({
                    "id": docs[o_idx].doc_id,
                    "short_id": docs[o_idx].short_id,
                    "relation_type": rel_cn,
                    "verbatim_ratio": round(vr, 6),
                    "verbatim_chars": int(pair_v_chars[d_idx, o_idx]),
                    "paraphrase_all_ratio": round(pa, 6),
                    "paraphrase_non_verbatim_ratio": round(pn, 6),
                })
        ranked_sources.sort(key=lambda x: (-x["verbatim_ratio"], -x["paraphrase_all_ratio"], x["id"]))

        per_report[str(doc.doc_id)] = {
            "short_id": doc.short_id,
            "total_clean_chars": L,
            "verbatim_chars": v_chars,
            "verbatim_ratio": round(v_ratio, 6),
            "verbatim_by_source": src_summary,
            "total_unit_chars": total_u_chars,
            "unit_count": eu - su,
            "paraphrase_all_ratio": round(para_all_chars / total_u_chars if total_u_chars else 0.0, 6),
            "paraphrase_non_verbatim_ratio": round(para_nv_chars / total_u_chars if total_u_chars else 0.0, 6),
            "top_text_sources": ranked_sources[:3],
        }

    # Export pairs
    pairs_out = []
    for i in range(num_docs):
        for j in range(i + 1, num_docs):
            v_ab = float(pair_v_ratio[i, j])
            v_ba = float(pair_v_ratio[j, i])
            pa_ab = float(pair_para_all[i, j])
            pa_ba = float(pair_para_all[j, i])
            pn_ab = float(pair_para_nv[i, j])
            pn_ba = float(pair_para_nv[j, i])
            if max(v_ab, v_ba) < 0.01 and max(pa_ab, pa_ba) < 0.05:
                continue

            rel_cn, _ = classify_relation(docs[i].doc_id, docs[j].doc_id, same_group_set, cross_inst_set, unclassified_set)

            verbatim_excerpts = []
            if max(v_ab, v_ba) >= 0.03:
                pm = pair_masks.get((i, j))
                if pm is not None:
                    spans = extract_spans_from_mask(pm, n)
                    spans.sort(key=lambda sp: (-(sp[1] - sp[0] + 1), sp[0]))
                    for s_a, e_a in spans[:8]:
                        txt_a, sec_a, ln_a = render_raw_excerpt(docs[i], s_a, e_a)
                        txt_b, sec_b, ln_b = locate_in_doc_b(docs[i], docs[j], s_a, e_a, n)
                        verbatim_excerpts.append({
                            "section_a": sec_a,
                            "section_b": sec_b,
                            "line_a": ln_a,
                            "line_b": ln_b,
                            "clean_len": e_a - s_a + 1,
                            "text_a": txt_a[:320] + ("……" if len(txt_a) > 320 else ""),
                            "text_b": txt_b[:320] + ("……" if len(txt_b) > 320 else ""),
                        })

            para_excerpts = []
            if max(pa_ab, pa_ba) >= 0.05:
                cands = pair_para_matches.get((i, j), [])
                cands_sorted = sorted(cands, key=lambda x: (-x[0], -all_units[x[1]]["clean_len"]))
                used_u: Set[int] = set()
                used_v: Set[int] = set()
                for sc, ug, vg in cands_sorted:
                    if ug in used_u or vg in used_v:
                        continue
                    used_u.add(ug)
                    used_v.add(vg)
                    ua, ub = all_units[ug], all_units[vg]
                    para_excerpts.append({
                        "score": round(sc, 4),
                        "section_a": ua["section"],
                        "section_b": ub["section"],
                        "line_a": ua["line_start"],
                        "line_b": ub["line_start"],
                        "verbatim_internal_ratio_a": round(ua["verbatim_internal_ratio"], 4),
                        "text_a": ua["text"][:300] + ("……" if len(ua["text"]) > 300 else ""),
                        "text_b": ub["text"][:300] + ("……" if len(ub["text"]) > 300 else ""),
                    })
                    if len(para_excerpts) >= 5:
                        break

            pairs_out.append({
                "id_a": docs[i].doc_id,
                "id_b": docs[j].doc_id,
                "short_a": docs[i].short_id,
                "short_b": docs[j].short_id,
                "relation_type": rel_cn,
                "verbatim_chars_a": int(pair_v_chars[i, j]),
                "verbatim_chars_b": int(pair_v_chars[j, i]),
                "verbatim_a_in_b": round(v_ab, 6),
                "verbatim_b_in_a": round(v_ba, 6),
                "paraphrase_all_a_in_b": round(pa_ab, 6),
                "paraphrase_all_b_in_a": round(pa_ba, 6),
                "paraphrase_non_verbatim_a_in_b": round(pn_ab, 6),
                "paraphrase_non_verbatim_b_in_a": round(pn_ba, 6),
                "verbatim_excerpts": verbatim_excerpts,
                "paraphrase_excerpts": para_excerpts,
            })

    pairs_out.sort(key=lambda p: (-max(p["verbatim_a_in_b"], p["verbatim_b_in_a"]), -max(p["paraphrase_all_a_in_b"], p["paraphrase_all_b_in_a"]), p["id_a"], p["id_b"]))

    v_ratios = sorted(per_report[str(d.doc_id)]["verbatim_ratio"] for d in docs)
    rel_counter = Counter(p["relation_type"] for p in pairs_out)

    # Check noise terms across all exported excerpts
    noise_hits = 0
    for p in pairs_out:
        for ex in p["verbatim_excerpts"]:
            combined = ex["text_a"] + ex["text_b"]
            if "|---|" in combined or "images/fig" in combined or "imagesfig" in combined.lower() or "```" in combined:
                noise_hits += 1

    # Max cross-topic cosine
    max_cross_cos = 0.0
    if vocab_size > 0 and num_units >= 2:
        for d_idx in range(num_docs):
            su, eu = doc_unit_ranges[d_idx]
            for o_idx in range(d_idx + 1, num_docs):
                osu, oeu = doc_unit_ranges[o_idx]
                if eu <= su or oeu <= osu:
                    continue
                _, rk = classify_relation(docs[d_idx].doc_id, docs[o_idx].doc_id, same_group_set, cross_inst_set, unclassified_set)
                if rk == "cross_topic":
                    mv = float(sim[su:eu, osu:oeu].max())
                    if mv > max_cross_cos:
                        max_cross_cos = mv

    result = {
        "config": {
            "verbatim_n": n,
            "paraphrase_threshold": threshold,
            "min_unit_chars": args.min_unit_chars,
            "tfidf_vocab_size": vocab_size,
            "total_units": num_units,
            "cleaning_rules_summary": {
                "yaml_frontmatter_stripped": "^---\\r?\\n.*?\\r?\\n---\\r?\\n",
                "references_section_stripped": "\\n#+\\s*参考文献[\\s\\S]*$",
                "image_regex": "嵌套方括号兼容: ![(?:\\\\.|[^\\[\\]]|\\[[^\\]]*\\])*]([^)]*)",
                "deduplication_rule": "布尔并集掩码 any_hit 去重统计",
            },
        },
        "per_report": per_report,
        "pairs": pairs_out,
        "calibration_notes": {
            "syntax_noise_excerpts": noise_hits,
            "clean_chars_image_path_leaks": leaked,
            "overlap_between_source_categories_reports": overlap_reports,
            "stripped_after_refs_reports": [
                {"id": d.doc_id, "short_id": d.short_id, "headings": d.stripped_after_refs}
                for d in docs if d.stripped_after_refs
            ],
            "max_cross_topic_cosine": round(max_cross_cos, 4),
            "summary_stats": {
                "report_count": num_docs,
                "total_clean_chars_all": total_clean_all,
                "verbatim_ratio_min": v_ratios[0] if v_ratios else 0.0,
                "verbatim_ratio_median": v_ratios[len(v_ratios) // 2] if v_ratios else 0.0,
                "verbatim_ratio_mean": round(sum(v_ratios) / len(v_ratios), 6) if v_ratios else 0.0,
                "verbatim_ratio_max": v_ratios[-1] if v_ratios else 0.0,
                "exported_pairs_total": len(pairs_out),
                "exported_pairs_by_relation": dict(rel_counter),
            },
        },
    }

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Text results written: {out_path} ({len(pairs_out)} pairs, syntax_noise_excerpts={noise_hits})")


if __name__ == "__main__":
    main()
