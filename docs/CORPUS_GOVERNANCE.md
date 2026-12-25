# StudyReg AI — Corpus Governance & Source Registry

**Status:** Active (Phase 2D-A)
**Scope:** Official university study and examination regulations used for ingestion verification and real-world RAG evaluation.

---

## 1. Directory Layout & Git Exclusions

| Path | Tracked in Git? | Purpose |
| --- | --- | --- |
| `eval/corpus/source_registry.schema.json` | Yes | Canonical JSON Schema exported from `CorpusSourceRegistry` |
| `eval/corpus/source_registry.template.json` | Yes | Clearly marked placeholder template (`is_template: true`) |
| `eval/corpus/raw/` | Ignored (`.gitkeep` only) | Original unmodified official PDFs (never committed without verified redistribution rights) |
| `eval/corpus/processed/` | Ignored (`.gitkeep` only) | Derived extraction/chunking diagnostics for local evaluation |
| `eval/corpus/annotations/` | Ignored (`.gitkeep` only) | Human-annotated golden evaluation datasets referencing official corpus sources |

---

## 2. Source Acquisition & Verification Rules

Every official regulation added to a local source registry must satisfy:

1. **Authoritative origin only:** Obtain directly from the issuing university or official gazette (*Amtliches Mitteilungsblatt*, *Verkündungsblatt*). Never use unofficial mirrors.
2. **Metadata verification:** Record `source_id`, `official_title`, `issuing_institution`, `issuing_authority`, `regulation_type`, `language`, `institution_code`, `program_code` (when programme-specific), `degree_level`, `regulation_version`, `cohort_applicability`, `effective_from`/`effective_to`, `official_publication_url`, `access_date`, and `licence_and_access_rights`.
3. **Immutable provenance:** Keep the original PDF unchanged under `eval/corpus/raw/` and compute its lowercase 64-hex `sha256_checksum`.
4. **Version & legal-relationship integrity:** Never merge distinct regulation versions. Record explicit `amends_source_ids` and `supersedes_source_ids` only when supported by the official text.
5. **Privacy & copyright:** Do not include student personal data. Do not commit copyrighted PDFs unless redistribution rights are explicitly verified and documented.
6. **Zero fabrication:** Missing documents, dates, checksums, or approvals must remain `null` / `pending_verification` rather than invented.

---

## 3. Offline Registry Validation CLI

Validation runs strictly offline and never downloads documents or makes network calls:

```bash
python -m studyreg.eval validate-corpus --registry eval/corpus/source_registry.template.json
python -m studyreg.eval validate-corpus --registry eval/corpus/source_registry.json --corpus-root eval/corpus
```

Checks enforced:
- Unique `source_id` values (`DUPLICATE_SOURCE_ID`).
- Valid languages (`de`, `en`, `de-en`), regulation types, and document formats.
- Date order (`effective_to >= effective_from`).
- Valid `http://` or `https://` publication URLs.
- Valid 64-hex SHA-256 format and actual file digest verification (`SHA256_MISMATCH`) when local files exist.
- Safe relative paths (rejects absolute paths, drive letters, and `..` directory traversal).
- Reference integrity for `amends_source_ids` and `supersedes_source_ids` (no missing targets, self-references, or duplicate entries).
- Warnings for missing optional provenance fields (`access_date`, `effective_from`, `cohort_applicability`, `program_code`, `sha256_checksum`, `local_relative_path`).

---

## 4. Mapping Corpus Sources to Database UUIDs

After ingesting an official document through the existing StudyReg AI upload/ingestion pipeline, bind the stable `source_id` to its database identifiers using `CorpusSourceMapping`:

- `source_id` → `institution_id`, `study_program_id` (nullable for institution-wide APO), `regulation_id`, `regulation_version_id`, `source_document_id`.

Never invent or hardcode database UUIDs inside annotation files prior to actual ingestion.
