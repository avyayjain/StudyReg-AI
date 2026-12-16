"""Quality metrics, page coverage, and Phase 1E-A Docling adoption gate evaluator."""

from __future__ import annotations

import re
import statistics
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from typing import Any

from scripts.benchmarks.pdf_extraction.adapters.common import (
    DocumentExtractionResult,
    ExtractedTable,
)
from scripts.benchmarks.pdf_extraction.environment import (
    MIN_AVAILABLE_RAM_BYTES,
    MIN_FREE_DISK_AFTER_BYTES,
    PROJECT_BUDGET_BYTES,
)
from scripts.benchmarks.pdf_extraction.manifest import GoldAnnotations

MIN_READING_ORDER_IMPROVEMENT = 0.05
MIN_TABLE_F1_IMPROVEMENT = 0.05
MAX_NATIVE_TEXT_REGRESSION = 0.02
MAX_80_PAGE_RUNTIME_SECONDS = 180.0


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.replace("\r\n", "\n").split())


def levenshtein_distance(seq_a: Sequence[Any], seq_b: Sequence[Any]) -> int:
    """Compute exact Levenshtein edit distance over character or token sequences."""
    len_a, len_b = len(seq_a), len(seq_b)
    if len_a == 0:
        return len_b
    if len_b == 0:
        return len_a
    if len_a < len_b:
        seq_a, seq_b = seq_b, seq_a
        len_a, len_b = len_b, len_a

    prev = list(range(len_b + 1))
    for item_a in seq_a:
        curr = [prev[0] + 1]
        for j, item_b in enumerate(seq_b):
            cost = 0 if item_a == item_b else 1
            curr.append(min(prev[j + 1] + 1, curr[j] + 1, prev[j] + cost))
        prev = curr
    return prev[-1]


def compute_cer(reference: str, hypothesis: str) -> float:
    """Compute Character Error Rate (`edits / max(len(reference), 1)`)."""
    ref = reference.replace("\r\n", "\n").strip()
    hyp = hypothesis.replace("\r\n", "\n").strip()
    if not ref:
        return 0.0 if not hyp else 1.0
    return levenshtein_distance(ref, hyp) / len(ref)


def compute_wer(reference: str, hypothesis: str) -> float:
    """Compute Word Error Rate (`word_edits / max(len(ref_words), 1)`)."""
    ref_words = re.findall(r"\S+", reference)
    hyp_words = re.findall(r"\S+", hypothesis)
    if not ref_words:
        return 0.0 if not hyp_words else 1.0
    return levenshtein_distance(ref_words, hyp_words) / len(ref_words)


def _similarity(a: str, b: str) -> float:
    norm_a = _normalize_whitespace(a)
    norm_b = _normalize_whitespace(b)
    if not norm_a and not norm_b:
        return 1.0
    if not norm_a or not norm_b:
        return 0.0
    return SequenceMatcher(None, norm_a, norm_b).ratio()


def compute_symbol_preservation(
    expected_tokens: Sequence[str],
    extracted_text: str,
) -> tuple[float, int, int]:
    """Return `(preservation_ratio, preserved_count, total_count)` for legal/umlaut tokens."""
    if not expected_tokens:
        return 1.0, 0, 0
    normalized_haystack = _normalize_whitespace(extracted_text)
    preserved = 0
    for token in expected_tokens:
        if _normalize_whitespace(token) in normalized_haystack:
            preserved += 1
    return preserved / len(expected_tokens), preserved, len(expected_tokens)


def compute_block_recall_precision(
    expected_blocks: Sequence[str],
    extracted_blocks: Sequence[str],
    *,
    similarity_threshold: float = 0.75,
) -> tuple[float, float]:
    """Compute 1:1 greedy block-level recall and precision over block strings."""
    if not expected_blocks and not extracted_blocks:
        return 1.0, 1.0
    if not expected_blocks:
        return 1.0, 0.0
    if not extracted_blocks:
        return 0.0, 0.0

    used_extracted: set[int] = set()
    matched = 0
    for exp in expected_blocks:
        best_idx = -1
        best_score = 0.0
        for idx, ext in enumerate(extracted_blocks):
            if idx in used_extracted:
                continue
            score = _similarity(exp, ext)
            if score >= similarity_threshold and score > best_score:
                best_score = score
                best_idx = idx
        if best_idx >= 0:
            used_extracted.add(best_idx)
            matched += 1

    recall = matched / len(expected_blocks)
    precision = matched / len(extracted_blocks)
    return recall, precision


@dataclass(frozen=True, slots=True)
class ReadingOrderMetrics:
    """Omission-sensitive reading-order summary over the full expected-pair denominator."""

    pairwise_accuracy: float
    correctly_ordered_pct: float
    missing_blocks: int
    duplicated_blocks: int
    expected_block_count: int
    concordant_pairs: int = 0
    total_expected_pairs: int = 0


def evaluate_reading_order(
    expected_blocks: Sequence[str],
    extracted_blocks: Sequence[str],
    *,
    similarity_threshold: float = 0.75,
) -> ReadingOrderMetrics:
    """Evaluate reading order over the full `N*(N-1)/2` expected block-pair denominator.

    Each expected block aligns at most once (1:1) to an extracted block; omitted blocks remain
    unmatched (`None`), so missing pairs count against the full expected denominator rather than
    being excluded. Extra duplicate extracted blocks increment `duplicated_blocks` and cannot match
    additional expected blocks or raise `pairwise_accuracy`.
    """
    n_exp = len(expected_blocks)
    if n_exp == 0:
        return ReadingOrderMetrics(
            pairwise_accuracy=1.0,
            correctly_ordered_pct=1.0,
            missing_blocks=0,
            duplicated_blocks=0,
            expected_block_count=0,
            concordant_pairs=0,
            total_expected_pairs=0,
        )

    aligned_positions: list[int | None] = [None] * n_exp
    used_ext: set[int] = set()
    missing = 0
    for exp_idx, exp in enumerate(expected_blocks):
        best_idx = -1
        best_score = 0.0
        for idx, ext in enumerate(extracted_blocks):
            if idx in used_ext:
                continue
            score = _similarity(exp, ext)
            if score >= similarity_threshold and score > best_score:
                best_score = score
                best_idx = idx
        if best_idx >= 0:
            used_ext.add(best_idx)
            aligned_positions[exp_idx] = best_idx
        else:
            missing += 1

    # Count unused extracted blocks that duplicate any expected block text.
    duplicated = 0
    for idx, ext in enumerate(extracted_blocks):
        if idx in used_ext:
            continue
        if any(_similarity(exp, ext) >= similarity_threshold for exp in expected_blocks):
            duplicated += 1

    matched_positions = [pos for pos in aligned_positions if pos is not None]

    # Full expected-pair denominator: any pair with a missing block contributes 0 concordant pairs.
    if n_exp == 1:
        total_pairs = 0
        concordant = 1 if aligned_positions[0] is not None else 0
        pairwise = 1.0 if aligned_positions[0] is not None else 0.0
    else:
        total_pairs = n_exp * (n_exp - 1) // 2
        concordant = 0
        for i in range(n_exp):
            pos_i = aligned_positions[i]
            if pos_i is None:
                continue
            for j in range(i + 1, n_exp):
                pos_j = aligned_positions[j]
                if pos_j is not None and pos_i < pos_j:
                    concordant += 1
        pairwise = concordant / total_pairs

    # Longest increasing subsequence over matched indices relative to total expected blocks.
    lis_tails: list[int] = []
    for pos in matched_positions:
        k = bisect_left(lis_tails, pos)
        if k == len(lis_tails):
            lis_tails.append(pos)
        else:
            lis_tails[k] = pos
    correctly_ordered = len(lis_tails) / n_exp

    return ReadingOrderMetrics(
        pairwise_accuracy=pairwise,
        correctly_ordered_pct=correctly_ordered,
        missing_blocks=missing,
        duplicated_blocks=duplicated,
        expected_block_count=n_exp,
        concordant_pairs=concordant,
        total_expected_pairs=total_pairs,
    )


@dataclass(frozen=True, slots=True)
class TableEvalMetrics:
    """Table detection, structural accuracy, cell F1, and header-association metrics."""

    detection_recall: float
    detection_precision: float
    row_col_count_accuracy: float
    cell_precision: float
    cell_recall: float
    cell_f1: float
    structure_exact_match_rate: float
    merged_multiline_preservation: float
    header_association_accuracy: float
    table_count_evaluated: int
    false_positive_tables: int = 0
    unmatched_predicted_cells: int = 0


def _table_cell_map(
    cells: Sequence[dict[str, Any]],
) -> dict[tuple[int, int], tuple[str, int, int, bool]]:
    mapping: dict[tuple[int, int], tuple[str, int, int, bool]] = {}
    for c in cells:
        key = (int(c["row"]), int(c["col"]))
        mapping[key] = (
            _normalize_whitespace(str(c["text"])),
            int(c.get("row_span", 1)),
            int(c.get("col_span", 1)),
            bool(c.get("is_header", False)),
        )
    return mapping


def _score_table_pair(
    gold_table: dict[str, Any],
    pred_table: ExtractedTable,
) -> tuple[int, int, int, bool, int, int, int, int]:
    gold_cells = _table_cell_map(gold_table.get("cells", []))
    pred_cells = {
        (c.row, c.col): (_normalize_whitespace(c.text), c.row_span, c.col_span, c.is_header)
        for c in pred_table.cells
    }
    matched_cells = 0
    for key, (g_text, _, _, _) in gold_cells.items():
        pred_entry = pred_cells.get(key)
        if pred_entry is not None and pred_entry[0] == g_text:
            matched_cells += 1

    exact_dims = pred_table.num_rows == int(gold_table["num_rows"]) and pred_table.num_cols == int(
        gold_table["num_cols"]
    )
    exact_struct = (
        exact_dims
        and len(gold_cells) == len(pred_cells)
        and all(
            key in pred_cells
            and pred_cells[key][0] == g_vals[0]
            and pred_cells[key][1] == g_vals[1]
            and pred_cells[key][2] == g_vals[2]
            for key, g_vals in gold_cells.items()
        )
    )

    special_total = 0
    special_ok = 0
    for c in gold_table.get("cells", []):
        r_span = int(c.get("row_span", 1))
        c_span = int(c.get("col_span", 1))
        is_multiline_hdr = bool(c.get("is_header", False)) and "\n" in str(c.get("text", ""))
        if r_span > 1 or c_span > 1 or is_multiline_hdr:
            special_total += 1
            pred_entry = pred_cells.get((int(c["row"]), int(c["col"])))
            if (
                pred_entry is not None
                and pred_entry[0] == _normalize_whitespace(str(c["text"]))
                and pred_entry[1] == r_span
                and pred_entry[2] == c_span
            ):
                special_ok += 1

    assoc_total = len(gold_table.get("header_associations", []))
    assoc_ok = 0
    for assoc in gold_table.get("header_associations", []):
        r = int(assoc["row"])
        col = int(assoc["col"])
        want_hdr = _normalize_whitespace(str(assoc["header_text"]))
        want_val = _normalize_whitespace(str(assoc["value_text"]))
        val_entry = pred_cells.get((r, col))
        if val_entry is None or val_entry[0] != want_val:
            continue
        # Verify the associated header exists in the same column (`is_header` or upper row < r).
        has_hdr = any(
            pred_col == col and pred_row < r and want_hdr in p_text
            for (pred_row, pred_col), (p_text, _, _, _) in pred_cells.items()
        )
        if has_hdr:
            assoc_ok += 1

    return (
        matched_cells,
        len(gold_cells),
        len(pred_cells),
        exact_struct,
        special_ok,
        special_total,
        assoc_ok,
        assoc_total,
    )


def evaluate_tables(
    gold_tables: Sequence[dict[str, Any]],
    extractions_by_doc: dict[str, DocumentExtractionResult],
    *,
    annotated_pages: set[tuple[str, int]] | None = None,
) -> TableEvalMetrics:
    """Evaluate gold tables vs extracted tables 1:1, accounting for all unmatched FPs."""
    in_scope_pages: set[tuple[str, int]] | None = None
    if annotated_pages is not None:
        in_scope_pages = set(annotated_pages) | {
            (str(g["doc_id"]), int(g["page_number"])) for g in gold_tables
        }

    detected = 0
    dim_matches = 0
    struct_matches = 0
    tot_tp = 0
    tot_gold_cells = 0
    tot_pred_cells = 0
    tot_special_ok = 0
    tot_special = 0
    tot_assoc_ok = 0
    tot_assoc = 0

    matched_gold: dict[
        int, tuple[ExtractedTable, tuple[int, int, int, bool, int, int, int, int]]
    ] = {}
    used_pred_keys: set[tuple[str, int, int]] = set()

    # Deterministic 1:1 global best-match assignment per `(doc_id, page_number)`.
    candidate_links: list[
        tuple[
            int,
            int,
            int,
            int,
            int,
            str,
            int,
            int,
            ExtractedTable,
            tuple[int, int, int, bool, int, int, int, int],
        ]
    ] = []
    for g_idx, gold in enumerate(gold_tables):
        doc_id = str(gold["doc_id"])
        page_num = int(gold["page_number"])
        doc_res = extractions_by_doc.get(doc_id)
        if doc_res is None or doc_res.error:
            continue
        for page in doc_res.pages:
            if page.page_number != page_num:
                continue
            for p_idx, cand in enumerate(page.tables):
                stats = _score_table_pair(gold, cand)
                if stats[0] <= 0:
                    continue
                exact_dims = int(
                    cand.num_rows == int(gold["num_rows"])
                    and cand.num_cols == int(gold["num_cols"])
                )
                candidate_links.append(
                    (
                        stats[0],
                        exact_dims,
                        -g_idx,
                        -p_idx,
                        g_idx,
                        doc_id,
                        page_num,
                        p_idx,
                        cand,
                        stats,
                    )
                )
            break

    candidate_links.sort(key=lambda row: row[:4], reverse=True)
    for _, _, _, _, g_idx, doc_id, page_num, p_idx, cand, stats in candidate_links:
        pred_key = (doc_id, page_num, p_idx)
        if g_idx in matched_gold or pred_key in used_pred_keys:
            continue
        matched_gold[g_idx] = (cand, stats)
        used_pred_keys.add(pred_key)

    for g_idx, gold in enumerate(gold_tables):
        if g_idx not in matched_gold:
            gold_cells = _table_cell_map(gold.get("cells", []))
            tot_gold_cells += len(gold_cells)
            tot_special += sum(
                1
                for c in gold.get("cells", [])
                if int(c.get("row_span", 1)) > 1
                or int(c.get("col_span", 1)) > 1
                or (bool(c.get("is_header", False)) and "\n" in str(c.get("text", "")))
            )
            tot_assoc += len(gold.get("header_associations", []))
            continue

        best_pred, stats = matched_gold[g_idx]
        detected += 1
        if best_pred.num_rows == int(gold["num_rows"]) and best_pred.num_cols == int(
            gold["num_cols"]
        ):
            dim_matches += 1
        tp, g_cnt, p_cnt, exact_struct, sp_ok, sp_tot, as_ok, as_tot = stats
        tot_tp += tp
        tot_gold_cells += g_cnt
        tot_pred_cells += p_cnt
        if exact_struct:
            struct_matches += 1
        tot_special_ok += sp_ok
        tot_special += sp_tot
        tot_assoc_ok += as_ok
        tot_assoc += as_tot

    # Count every unmatched predicted table and all of its cells as false positives.
    false_positive_tables = 0
    unmatched_predicted_cells = 0
    for doc_id in sorted(extractions_by_doc):
        doc_res = extractions_by_doc[doc_id]
        if doc_res.error:
            continue
        for page in doc_res.pages:
            if in_scope_pages is not None and (doc_id, page.page_number) not in in_scope_pages:
                continue
            for p_idx, pred_tbl in enumerate(page.tables):
                if (doc_id, page.page_number, p_idx) in used_pred_keys:
                    continue
                false_positive_tables += 1
                unique_cells = {(c.row, c.col) for c in pred_tbl.cells}
                fp_cells = len(unique_cells)
                unmatched_predicted_cells += fp_cells
                tot_pred_cells += fp_cells

    n_tables = len(gold_tables)
    total_pred_tables = detected + false_positive_tables
    if n_tables == 0 and total_pred_tables == 0:
        return TableEvalMetrics(
            detection_recall=1.0,
            detection_precision=1.0,
            row_col_count_accuracy=1.0,
            cell_precision=1.0,
            cell_recall=1.0,
            cell_f1=1.0,
            structure_exact_match_rate=1.0,
            merged_multiline_preservation=1.0,
            header_association_accuracy=1.0,
            table_count_evaluated=0,
            false_positive_tables=0,
            unmatched_predicted_cells=0,
        )

    prec = tot_tp / tot_pred_cells if tot_pred_cells > 0 else 0.0
    rec = tot_tp / tot_gold_cells if tot_gold_cells > 0 else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    det_rec = detected / n_tables if n_tables > 0 else 0.0
    det_prec = detected / total_pred_tables if total_pred_tables > 0 else 0.0

    return TableEvalMetrics(
        detection_recall=det_rec,
        detection_precision=det_prec,
        row_col_count_accuracy=dim_matches / n_tables if n_tables > 0 else 0.0,
        cell_precision=prec,
        cell_recall=rec,
        cell_f1=f1,
        structure_exact_match_rate=struct_matches / n_tables if n_tables > 0 else 0.0,
        merged_multiline_preservation=(
            tot_special_ok / tot_special if tot_special > 0 else (1.0 if n_tables > 0 else 0.0)
        ),
        header_association_accuracy=(
            tot_assoc_ok / tot_assoc if tot_assoc > 0 else (1.0 if n_tables > 0 else 0.0)
        ),
        table_count_evaluated=n_tables,
        false_positive_tables=false_positive_tables,
        unmatched_predicted_cells=unmatched_predicted_cells,
    )


def evaluate_backend_quality(
    annotations: GoldAnnotations,
    extractions: Sequence[DocumentExtractionResult],
) -> dict[str, Any]:
    """Compute aggregate quality metrics across all annotated documents, pages, and tables."""
    by_doc = {r.doc_id: r for r in extractions}

    total_src_pages = sum(r.source_page_count for r in extractions)
    total_valid_pages = sum(len(r.extracted_page_numbers) for r in extractions if not r.error)
    failed_docs = [r.doc_id for r in extractions if r.error]
    missing_pages_by_doc = {r.doc_id: r.missing_pages for r in extractions if r.missing_pages}

    scanned_cers: list[float] = []
    all_wers: list[float] = []
    native_wers: list[float] = []
    block_recalls: list[float] = []
    block_precisions: list[float] = []
    sym_preserved = 0
    sym_total = 0

    single_pairwise: list[float] = []
    single_ordered: list[float] = []
    multi_pairwise: list[float] = []
    multi_ordered: list[float] = []
    missing_blocks_tot = 0
    dup_blocks_tot = 0

    fig_expected = 0
    fig_detected = 0
    fig_captions_expected = 0
    fig_captions_matched = 0
    fig_ocr_detected = 0

    for ann_page in annotations.pages:
        doc_id = str(ann_page["doc_id"])
        page_num = int(ann_page["page_number"])
        doc_res = by_doc.get(doc_id)
        ext_page = None
        if doc_res is not None and not doc_res.error:
            for cand in doc_res.pages:
                if cand.page_number == page_num:
                    ext_page = cand
                    break

        extracted_text = ext_page.full_text() if ext_page is not None else ""
        extracted_blocks = [b.text for b in ext_page.blocks] if ext_page is not None else []

        expected_text = ann_page.get("expected_text")
        if isinstance(expected_text, str) and expected_text.strip():
            wer = compute_wer(expected_text, extracted_text)
            all_wers.append(wer)
            if ann_page.get("is_native_text", False):
                native_wers.append(wer)
            if ann_page.get("is_scanned", False):
                scanned_cers.append(compute_cer(expected_text, extracted_text))

        tokens = ann_page.get("legal_tokens", [])
        if tokens:
            _, p_cnt, t_cnt = compute_symbol_preservation(tokens, extracted_text)
            sym_preserved += p_cnt
            sym_total += t_cnt

        exp_blocks_raw = [b["text"] for b in ann_page.get("expected_blocks", [])]
        if exp_blocks_raw:
            b_rec, b_prec = compute_block_recall_precision(exp_blocks_raw, extracted_blocks)
            block_recalls.append(b_rec)
            block_precisions.append(b_prec)

            ro = evaluate_reading_order(exp_blocks_raw, extracted_blocks)
            missing_blocks_tot += ro.missing_blocks
            dup_blocks_tot += ro.duplicated_blocks
            if ann_page["layout_type"] == "single_column":
                single_pairwise.append(ro.pairwise_accuracy)
                single_ordered.append(ro.correctly_ordered_pct)
            else:
                multi_pairwise.append(ro.pairwise_accuracy)
                multi_ordered.append(ro.correctly_ordered_pct)

        fig_ann = ann_page.get("expected_figures")
        if isinstance(fig_ann, dict):
            fig_expected += int(fig_ann.get("expected_count", 0))
            if ext_page is not None:
                fig_detected += len(ext_page.figures)
                fig_ocr_detected += sum(1 for f in ext_page.figures if (f.ocr_text or "").strip())
                pred_caps = " ".join(
                    filter(
                        None,
                        [
                            *(f.caption or "" for f in ext_page.figures),
                            *(f.nearby_text or "" for f in ext_page.figures),
                        ],
                    )
                )
            else:
                pred_caps = ""
            for cap in fig_ann.get("captions", []):
                fig_captions_expected += 1
                if _normalize_whitespace(str(cap)) in _normalize_whitespace(pred_caps):
                    fig_captions_matched += 1

    annotated_page_keys = {(str(p["doc_id"]), int(p["page_number"])) for p in annotations.pages}
    table_metrics = evaluate_tables(
        annotations.tables,
        by_doc,
        annotated_pages=annotated_page_keys,
    )
    all_pairwise = single_pairwise + multi_pairwise
    all_ordered = single_ordered + multi_ordered
    mean_native_wer = statistics.mean(native_wers) if native_wers else None

    return {
        "page_coverage": {
            "source_pages": total_src_pages,
            "valid_extracted_pages": total_valid_pages,
            "coverage_ratio": (total_valid_pages / total_src_pages if total_src_pages > 0 else 0.0),
            "failed_documents": failed_docs,
            "missing_pages_count": sum(len(v) for v in missing_pages_by_doc.values()),
            "missing_pages_by_doc": missing_pages_by_doc,
        },
        "text_extraction": {
            "scanned_cer": statistics.mean(scanned_cers) if scanned_cers else None,
            "mean_wer": statistics.mean(all_wers) if all_wers else None,
            "native_text_accuracy": (
                1.0 - mean_native_wer if mean_native_wer is not None else None
            ),
            "block_recall": statistics.mean(block_recalls) if block_recalls else None,
            "block_precision": statistics.mean(block_precisions) if block_precisions else None,
            "symbol_preservation_ratio": (sym_preserved / sym_total if sym_total > 0 else None),
            "symbol_preserved": sym_preserved,
            "symbol_total": sym_total,
        },
        "reading_order": {
            "overall_pairwise_accuracy": (statistics.mean(all_pairwise) if all_pairwise else None),
            "overall_correctly_ordered_pct": (
                statistics.mean(all_ordered) if all_ordered else None
            ),
            "single_column_pairwise": (
                statistics.mean(single_pairwise) if single_pairwise else None
            ),
            "multi_column_pairwise": (statistics.mean(multi_pairwise) if multi_pairwise else None),
            "missing_blocks": missing_blocks_tot,
            "duplicated_blocks": dup_blocks_tot,
        },
        "tables": asdict(table_metrics),
        "figures": {
            "expected_count": fig_expected,
            "detected_count": fig_detected,
            "captions_expected": fig_captions_expected,
            "captions_matched": fig_captions_matched,
            "figures_with_ocr_text": fig_ocr_detected,
        },
    }


@dataclass(frozen=True, slots=True)
class GateEvaluationResult:
    """Structured outcome across all 8 Phase 1E-A Docling adoption criteria."""

    recommendation: str
    gates: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize gate evaluation summary."""
        return {"recommendation": self.recommendation, "gates": dict(self.gates)}


def evaluate_adoption_gates(
    *,
    preflight_passed: bool,
    dataset_ready: bool,
    baseline_quality: dict[str, Any] | None,
    candidate_quality: dict[str, Any] | None,
    candidate_runtime: dict[str, Any] | None,
    candidate_resources: dict[str, Any] | None,
    licensing_all_clear: bool | None,
    ocr_prereq_ready: bool = True,
    ocr_prereq_info: dict[str, Any] | None = None,
) -> GateEvaluationResult:
    """Evaluate all 8 quantitative, resource, and licensing gates without lowering criteria."""
    if not preflight_passed:
        return GateEvaluationResult(
            recommendation="BLOCKED_RESOURCE_PREFLIGHT",
            gates={"preflight": {"passed": False, "status": "BLOCKED_RESOURCE_PREFLIGHT"}},
        )

    blocker_gates: dict[str, dict[str, Any]] = {}
    if not ocr_prereq_ready:
        blocker_gates["ocr_prerequisites"] = {
            "passed": False,
            "status": (
                ocr_prereq_info.get("status", "BLOCKED_OCR_LANGUAGE_PREREQUISITE")
                if ocr_prereq_info
                else "BLOCKED_OCR_LANGUAGE_PREREQUISITE"
            ),
            "missing_languages": (
                ocr_prereq_info.get("missing_languages", []) if ocr_prereq_info else []
            ),
            "issues": (
                ocr_prereq_info.get("issues", ["OCR prerequisite not met."])
                if ocr_prereq_info
                else ["OCR prerequisite not met."]
            ),
        }

    if (
        not ocr_prereq_ready
        or not dataset_ready
        or baseline_quality is None
        or candidate_quality is None
        or candidate_runtime is None
        or candidate_resources is None
    ):
        if not dataset_ready or baseline_quality is None or candidate_quality is None:
            blocker_gates["dataset_and_runs"] = {
                "passed": False,
                "status": "NOT_RUN",
                "reason": "Representative benchmark corpus or paired backend runs incomplete.",
            }
        return GateEvaluationResult(
            recommendation="INCONCLUSIVE",
            gates=blocker_gates,
        )

    base_ro = baseline_quality["reading_order"]["overall_pairwise_accuracy"]
    cand_ro = candidate_quality["reading_order"]["overall_pairwise_accuracy"]
    ro_delta = (cand_ro - base_ro) if (base_ro is not None and cand_ro is not None) else None
    gate_1 = ro_delta is not None and ro_delta >= MIN_READING_ORDER_IMPROVEMENT

    base_f1 = baseline_quality["tables"]["cell_f1"]
    cand_f1 = candidate_quality["tables"]["cell_f1"]
    f1_delta = (cand_f1 - base_f1) if (base_f1 is not None and cand_f1 is not None) else None
    gate_2 = f1_delta is not None and f1_delta >= MIN_TABLE_F1_IMPROVEMENT

    base_nat = baseline_quality["text_extraction"]["native_text_accuracy"]
    cand_nat = candidate_quality["text_extraction"]["native_text_accuracy"]
    nat_reg = (base_nat - cand_nat) if (base_nat is not None and cand_nat is not None) else None
    gate_3 = nat_reg is not None and nat_reg <= MAX_NATIVE_TEXT_REGRESSION

    cov = candidate_quality["page_coverage"]
    gate_4 = (
        cov["coverage_ratio"] == 1.0
        and len(cov["failed_documents"]) == 0
        and cov["missing_pages_count"] == 0
    )

    init_s = candidate_runtime.get("init_seconds")
    cold_init_s = candidate_runtime.get("cold_init_seconds", init_s)
    warm_init_s = candidate_runtime.get("warm_init_seconds", init_s)
    conv_med = candidate_runtime.get(
        "gate_80p_conversion_median_seconds",
        candidate_runtime.get("gate_80p_median_seconds")
        if "init_seconds" not in candidate_runtime
        else None,
    )
    cold_conv = candidate_runtime.get("gate_80p_cold_conversion_seconds", conv_med)
    warm_conv = candidate_runtime.get("gate_80p_warm_conversion_median_seconds", conv_med)

    cold_e2e = candidate_runtime.get("gate_80p_cold_end_to_end_seconds")
    if cold_e2e is None and cold_init_s is not None and cold_conv is not None:
        cold_e2e = float(cold_init_s) + float(cold_conv)

    warm_e2e = candidate_runtime.get("gate_80p_warm_end_to_end_seconds")
    if warm_e2e is None and warm_init_s is not None and warm_conv is not None:
        warm_e2e = float(warm_init_s) + float(warm_conv)

    worst_e2e: float | None = None
    if cold_e2e is not None and warm_e2e is not None:
        worst_e2e = max(float(cold_e2e), float(warm_e2e))

    gate_5 = (
        cold_e2e is not None
        and warm_e2e is not None
        and float(cold_e2e) <= MAX_80_PAGE_RUNTIME_SECONDS
        and float(warm_e2e) <= MAX_80_PAGE_RUNTIME_SECONDS
    )

    min_avail_ram = candidate_resources.get("min_system_avail_ram_bytes")
    gate_6 = min_avail_ram is not None and min_avail_ram >= MIN_AVAILABLE_RAM_BYTES

    total_budget_used = candidate_resources.get("total_project_plus_candidate_bytes")
    free_after = candidate_resources.get("free_disk_after_bytes")
    gate_7 = (
        total_budget_used is not None
        and free_after is not None
        and total_budget_used <= PROJECT_BUDGET_BYTES
        and free_after >= MIN_FREE_DISK_AFTER_BYTES
    )

    gate_8 = licensing_all_clear is True

    gates = {
        "gate_1_reading_order_improvement_5pp": {
            "passed": gate_1,
            "baseline": base_ro,
            "candidate": cand_ro,
            "delta": ro_delta,
        },
        "gate_2_table_f1_improvement_5pp": {
            "passed": gate_2,
            "baseline": base_f1,
            "candidate": cand_f1,
            "delta": f1_delta,
        },
        "gate_3_native_text_regression_le_2pp": {
            "passed": gate_3,
            "baseline": base_nat,
            "candidate": cand_nat,
            "regression": nat_reg,
        },
        "gate_4_page_coverage_100pct": {
            "passed": gate_4,
            "coverage_ratio": cov["coverage_ratio"],
            "failed_documents": cov["failed_documents"],
            "missing_pages_count": cov["missing_pages_count"],
        },
        "gate_5_runtime_80p_le_180s": {
            "passed": gate_5,
            "init_seconds": init_s,
            "conversion_median_seconds": conv_med,
            "cold_end_to_end_seconds": cold_e2e,
            "warm_end_to_end_seconds": warm_e2e,
            "median_seconds": worst_e2e,
            "threshold_seconds": MAX_80_PAGE_RUNTIME_SECONDS,
        },
        "gate_6_ram_headroom_ge_4gb": {
            "passed": gate_6,
            "min_system_avail_ram_bytes": min_avail_ram,
            "threshold_bytes": MIN_AVAILABLE_RAM_BYTES,
        },
        "gate_7_disk_budget_10gb_and_2gb_free": {
            "passed": gate_7,
            "total_project_plus_candidate_bytes": total_budget_used,
            "free_disk_after_bytes": free_after,
        },
        "gate_8_licensing_clear": {
            "passed": gate_8,
        },
    }

    all_passed = all(g["passed"] for g in gates.values())
    return GateEvaluationResult(
        recommendation="DOCLING_APPROVED" if all_passed else "PYMUPDF_BASELINE_RETAINED",
        gates=gates,
    )
