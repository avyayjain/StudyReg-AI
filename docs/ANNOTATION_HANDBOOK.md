# StudyReg AI — Golden Evaluation Annotation Handbook

**Status:** Active (Phase 2D-A / 2D-C)
**Schema:** Reuses `GoldenDataset` and `GoldenEvaluationCase` (`eval/schema/golden_dataset.schema.json`). Do not create a duplicate annotation schema.

---

## 1. Annotation Provenance & Review Tiers

Every case must explicitly record its review status in `annotation_provenance`:

| Prefix | Meaning | Allowed as Final Release Gate? |
| --- | --- | --- |
| `machine-candidate:` | Draft question produced automatically for triage | No |
| `human-reviewed:` | Authored/verified by one reviewer against official PDF | Preliminary only |
| `gold-verified:` | Verified against official PDF + adjudicated by second reviewer | Yes |

Synthetic templates must always keep `is_synthetic_example: true` and must never be mixed into a real-world gold dataset.

---

## 2. The 13 Required Annotation Categories

1. **Exact section lookup:** Questions citing explicit identifiers (e.g., `§ 14 Abs. 2`, `Section 4.2`).
2. **Examination attempts and retakes:** Maximum attempts, *Wiederholungsprüfungen*, *Freiversuch*.
3. **Admission and eligibility:** Enrollment requirements, language certificates, entry conditions.
4. **ECTS and prerequisites:** Credit requirements, module prerequisites, mandatory vs. elective credits.
5. **Registration and withdrawal deadlines:** Exam registration windows, late withdrawal rules, sick-leave deadlines.
6. **Thesis requirements and duration:** Admission criteria, duration, extensions, defense/colloquium rules.
7. **Cross-regulation references:** Questions requiring traversal between APO, FPO, module handbook, or appendices.
8. **Amendments and effective dates:** *Änderungssatzungen*, cohort-specific rules, `effective_on` transitions.
9. **English questions against German sources:** Cross-lingual `EN → DE` retrieval and citation grounding.
10. **German questions against English sources:** Cross-lingual `DE → EN` retrieval and citation grounding.
11. **Conflicting regulation versions:** Explicit conflict expectations (`expect_conflict: true`) where multiple sources disagree.
12. **Insufficient evidence and unanswerable questions:** `answerability: "unanswerable"` with explicit `expected_abstention_reason` (never omit the reason).
13. **Institution and programme authorization boundaries:** Cross-program or cross-institution queries expecting `expect_access_denied: true`.

---

## 3. Evidence, Fact Granularity & Page Conventions

- **Page numbers:** Use 1-indexed PDF page numbers matching `DocumentPage.page_number` and `Chunk.page_start`/`page_end`.
- **Expected answer facts:** Write short, atomic verifiable phrases (e.g., `"maximal drei Prüfungsversuche"`, `"30 ECTS"`). Avoid copying long multi-sentence paragraphs.
- **Expected targets:** Always resolve `institution_id`, `study_program_id`, `regulation_version_id`, `expected_regulation_ids`, `expected_version_ids`, `expected_source_document_ids`, and `expected_chunk_ids` from actual ingested database rows (`CorpusSourceMapping`).
- **Cross-reference chains:** Record ordered expected regulation/section hops in `cross_reference_chain` only when the official text explicitly cites the target.

---

## 4. Deterministic Evaluation Splits & Leakage Prevention

When dividing a real gold dataset into development/test splits:

- Group all versions and amendments of the same regulation family into the **same split**.
- Never place paraphrased or near-duplicate questions across splits.
- Keep `institution_id` and `study_program_id` boundaries explicit in every case.
- Record `dataset_version` and SHA-256 fingerprint (`compute_dataset_fingerprint`) for every run.

---

## 5. Review & Adjudication Procedure

1. Reviewer 1 drafts the case directly from the official PDF with exact page range, version, and atomic facts.
2. Reviewer 2 independently verifies answerability, section identifier, page range, effective date, and cross-references without seeing system output.
3. Disagreements on legal applicability, conflict status, or abstention reason are resolved explicitly and recorded in `reviewer_notes`.
4. Only after both reviewers sign off is `annotation_provenance` upgraded to `gold-verified:<initials>:<date>`.
