# StudyReg AI — Official Corpus Acquisition Checklist (Phase 2E)

**Network Limitation Recorded:** Outbound HTTP requests from the coding sandbox fail DNS resolution (`The remote name could not be resolved: 'www.htw-berlin.de'`). Web discovery succeeded and located authoritative university portals, but raw PDFs must be downloaded manually by the user into the gitignored directory `eval/corpus/raw/`.

---

## 1. Target Official PDFs to Download

Save each downloaded PDF **unchanged** under `eval/corpus/raw/<source_id>.pdf`. Never commit copyrighted PDFs to Git.

| # | `source_id` | Institution | Programme | Official Portal URL | Target Local File |
| --- | --- | --- | --- | --- | --- |
| 1 | `htw-rstpo-bama-current` | HTW Berlin | Institution-wide | https://www.htw-berlin.de/hochschule/aktuelles/amtliche-mitteilungsblaetter/ | `eval/corpus/raw/htw-rstpo-bama-current.pdf` |
| 2 | `htw-mpmd-stpo-current` | HTW Berlin | M.Sc. MPMD | https://www.htw-berlin.de/hochschule/aktuelles/amtliche-mitteilungsblaetter/ | `eval/corpus/raw/htw-mpmd-stpo-current.pdf` |
| 3 | `htw-mpmd-zzo-current` | HTW Berlin | M.Sc. MPMD | https://www.htw-berlin.de/hochschule/aktuelles/amtliche-mitteilungsblaetter/ | `eval/corpus/raw/htw-mpmd-zzo-current.pdf` |
| 4 | `htw-ai-master-amend-2025` | HTW Berlin | M.Sc. Angewandte Informatik | https://www.htw-berlin.de/studium/studiengaenge/studiengang/ordnungen/angewandte-informatik-master/ | `eval/corpus/raw/htw-ai-master-amend-2025.pdf` |
| 5 | `htw-imi-master-stpo-2016` | HTW Berlin | M.Sc. Int. Medieninformatik | https://www.htw-berlin.de/studium/studiengaenge/studiengang/ordnungen/internationaler-studiengang-medieninformatik-master/ | `eval/corpus/raw/htw-imi-master-stpo-2016.pdf` |
| 6 | `htw-mbae-lsm-stpo-2021` | HTW Berlin | MBA&E Life Science Mgmt | https://www.htw-berlin.de/en/studies/degree-programmes/studiengang/s133/program-regulations/ | `eval/corpus/raw/htw-mbae-lsm-stpo-2021.pdf` |
| 7 | `tu-berlin-allgstupo-de` | TU Berlin | Institution-wide | https://www.tu.berlin/ (Amtliches Mitteilungsblatt) | `eval/corpus/raw/tu-berlin-allgstupo-de.pdf` |

---

## 2. Manual Verification & Import Workflow

For each PDF downloaded into `eval/corpus/raw/`:

1. **Inspect PDF header, byte size, and SHA-256 checksum (offline):**
   ```powershell
   .\.venv\Scripts\python.exe -m studyreg.eval inspect-pdf --path eval/corpus/raw/htw-mpmd-stpo-current.pdf --corpus-root eval/corpus
   ```
2. **Update `eval/corpus/source_registry.json`:**
   - Replace portal URL with the direct official PDF permalink.
   - Set exact `regulation_version`, `effective_from`, `effective_to`, `cohort_applicability`, `access_date`, `local_relative_path`, `sha256_checksum`, and `verification_status: "verified"`.
   - Record `amends_source_ids` / `supersedes_source_ids` only when supported by the PDF text.
3. **Validate the registry offline:**
   ```powershell
   .\.venv\Scripts\python.exe -m studyreg.eval validate-corpus --registry eval/corpus/source_registry.json --corpus-root eval/corpus
   ```
4. **Ingest through the existing authenticated upload/worker pipeline** and write real PostgreSQL UUID bindings to `eval/corpus/processed/source_mappings.json` (gitignored).
5. **Annotate 40–60 real cases** in `eval/corpus/annotations/real_world_v1/dataset.json` (gitignored) following [ANNOTATION_HANDBOOK.md](./ANNOTATION_HANDBOOK.md).
6. **Audit dataset readiness and provenance tiers:**
   ```powershell
   .\.venv\Scripts\python.exe -m studyreg.eval audit-dataset --dataset-dir eval/corpus/annotations/real_world_v1/dataset.json --mappings eval/corpus/processed/source_mappings.json
   ```
