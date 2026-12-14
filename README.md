# StudyReg AI

**Modular, Local-First Bilingual RAG Foundation for University Study and Examination Regulations (*Studien- und Prüfungsordnungen*)**

> **Current Development Status:** **Phase 0, Task 4 (Alembic Migration Infrastructure)**  
> The project directory layout, editable foundation packaging, centralized Pydantic Settings (`src/studyreg/config/`), SQLAlchemy declarative `Base` metadata (`src/studyreg/db/base.py`), Alembic configuration (`alembic.ini`, `alembic/env.py`), and unit tests are in place. Runtime DB connections, ORM tables, applied migrations, PDF ingestion, retrieval, LLM inference, and the Streamlit UI are **planned** for subsequent tasks and phases and are **not yet implemented**.

---

## 1. Project Overview

**StudyReg AI** is an open-source, CPU-first Retrieval-Augmented Generation (RAG) system designed to help university students and academic staff look up rules from official German and English university study and examination regulations (*Studien- und Prüfungsordnungen*, *Modulhandbücher*, and *Änderungssatzungen*) with traceable page and section citations.

**Informational Aid Notice:** StudyReg AI is strictly an informational lookup tool—it does **not** provide legal advice or legally binding administrative decisions (*Verwaltungsakte*). Only the official PDF documents published by the university remain legally binding.

---

## 2. Problem Statement

University study and examination regulations are dense, cross-referenced PDF documents containing mixed prose, structured curriculum and ECTS tables (*Studienverlaufspläne*), workflow diagrams, and occasionally scanned annexes requiring OCR. Students—especially international students navigating German-language regulations—struggle to find exact rules using simple keyword search, while generic chatbots hallucinate rules or cite non-existent paragraphs.

StudyReg AI aims to solve this by combining layout-aware document ingestion, versioned storage, hybrid retrieval, and strict citation verification under a €0-API-budget, locally deployable architecture.

---

## 3. Project Objectives

When completed across its planned phases, StudyReg AI is intended to:

- Ingest German and English study and examination regulation PDFs (digital, scanned, and mixed-content).
- Extract paragraphs, section hierarchies (`§`, `Abs.`, `Anlage`), structured tables, diagrams, and embedded images.
- Preserve distinct regulation versions and historical effective dates without overwriting prior cohorts.
- Support cross-lingual semantic and lexical retrieval (German ↔ English) once embedding models and evaluation suites are integrated and tested.
- Generate grounded answers with exact document, section, and page citations, and explicitly abstain when retrieved evidence is insufficient.

---

## 4. Planned Architecture

StudyReg AI follows a **layered modular monolith** architecture with a `src/` package layout:

1. **Presentation Layer (`ui/`):** Planned Streamlit interface communicating exclusively with FastAPI over HTTP.
2. **API & Schema Layer (`src/studyreg/api/`, `src/studyreg/schemas/`):** Planned FastAPI REST endpoints and Pydantic v2 validation schemas.
3. **Application Services (`src/studyreg/services/`):** Planned orchestration for ingestion jobs, retrieval, grounding checks, and citation verification.
4. **Domain Pipelines (`src/studyreg/ingestion/`, `src/studyreg/retrieval/`):** Planned page-routed PDF/table/OCR extraction and hybrid PostgreSQL (`pgvector` + German/English `tsvector`) search.
5. **Model Provider Abstractions (`src/studyreg/providers/`):** Planned swappable interfaces for local CPU-friendly embedding models and local LLM runners (no paid cloud APIs).
6. **Persistence & Migrations (`src/studyreg/db/`, `src/studyreg/models/`, `alembic/`):** Planned SQLAlchemy 2.x ORM models and Alembic migrations backed by PostgreSQL 15 + `pgvector`.

Detailed specifications are documented in:
- [Product Requirements Document](docs/PRD.md)
- [Functional, Non-Functional & Security Requirements](docs/REQUIREMENTS.md)
- [System Architecture](docs/SYSTEM_ARCHITECTURE.md)
- [Technology Stack & Engineering Decisions](docs/TECH_STACK.md)
- [Phased Development Roadmap](docs/ROADMAP.md)

---

## 5. Technology Stack

| Layer | Planned Foundation Technology | Status |
| :--- | :--- | :--- |
| **Language** | Python 3.11 (`>=3.11,<3.13`) | Active (`.venv` on Python 3.11.17) |
| **Packaging & Tooling** | `setuptools`, `pytest`, `ruff` | Configured in `pyproject.toml` (not yet installed) |
| **Backend API** | FastAPI, Uvicorn, Pydantic v2, Pydantic Settings, HTTPX | Specified in `pyproject.toml` (planned Task 2+) |
| **Database & Vector Store** | PostgreSQL 15 + `pgvector`, SQLAlchemy 2.x, `psycopg[binary]`, Alembic | Specified in `pyproject.toml` (planned Task 3–4) |
| **PDF & OCR (Deferred)** | PyMuPDF, Tesseract OCR (`deu+eng`), Docling | Planned for Phase 1 ingestion |
| **UI (Deferred)** | Streamlit | Planned for Phase 1 UI |
| **Orchestration (Phase 2)** | LangChain / LangGraph | Explicitly excluded during Phase 0 |

---

## 6. System Requirements

Target local development environment:
- **OS:** Windows 11 (or Linux via Docker Engine)
- **Python:** 3.11.x (`>=3.11,<3.13`)
- **Database:** PostgreSQL 15 with `pgvector` extension enabled
- **Hardware:** 16 GB system RAM, CPU-first execution (no reliance on 2 GB VRAM GPU for large LLMs)
- **Storage Budget:** Maximum **10 GB** total for project code, virtual environment, local models, and document artifacts
- **External API Budget:** **€0** (local open-source tooling only; no paid cloud LLM APIs)

---

## 7. Project Directory Structure

```text
StudyReg AI/
├── .env.example                 # Environment variable template (tracked)
├── .gitignore                   # Storage-conscious ignore policy
├── README.md                    # Project overview and Phase 0 guide
├── pyproject.toml               # Setuptools src-layout packaging, pytest & ruff config
├── alembic/
│   └── versions/                # Database migration revisions (Task 4)
├── data/                        # Runtime PDFs, OCR temp files, page PNGs (gitignored)
├── docs/                        # Product, requirements, architecture, stack & roadmap docs
├── eval/                        # Golden Evaluation Dataset structure (Task 6)
├── scripts/                     # Operational and verification CLI scripts
├── src/
│   └── studyreg/
│       ├── __init__.py
│       ├── main.py              # Application entry point (stub)
│       ├── api/                 # FastAPI routers & dependencies
│       │   └── routes/
│       ├── config/              # Centralized Pydantic Settings & logging (Task 2)
│       ├── db/                  # SQLAlchemy engine, base, session (Task 3)
│       ├── ingestion/           # PDF/table/OCR extractors
│       ├── models/              # SQLAlchemy ORM models
│       ├── providers/           # Swappable embedding & LLM interfaces (Task 5)
│       │   ├── embeddings/
│       │   └── llm/
│       ├── retrieval/           # Hybrid search logic
│       ├── schemas/             # Pydantic v2 schemas
│       └── services/            # Business logic services
├── tests/
│   ├── unit/                    # Fast unit tests
│   └── integration/             # Database / pgvector integration tests
└── ui/                          # Initial Streamlit frontend (Phase 1)
```

---

## 8. Development Environment Setup

1. Ensure **Python 3.11**, **PostgreSQL 15** (with `pgvector`), and **Git** are installed.
2. Clone or open the repository directory in PyCharm.
3. Copy `.env.example` to `.env` when ready for Task 2+ configuration and supply your local PostgreSQL credentials (never commit `.env`):
   ```powershell
   Copy-Item .env.example .env
   ```

---

## 9. Python Virtual Environment Activation (Windows PowerShell)

Activate the existing `.venv` environment from the repository root:

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell script execution is restricted in your current shell session:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

---

## 10. Editable Package Installation

Install the Phase 0 foundation and development dependencies inside `.venv`:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## 11. Configuration

Centralized settings are implemented in `src/studyreg/config/settings.py` using `pydantic-settings` and exposed via `get_settings()`.

- **Configuration Source:** Settings load from the project-root `.env` file (UTF-8 encoded), ignoring unknown extra variables.
- **Creating Local `.env`:** Copy the tracked template to a private local file before filling in local values:
  ```powershell
  Copy-Item .env.example .env
  ```
- **Component-Based Database Variables:** Instead of manually assembling connection URLs, `.env` defines `DATABASE_USER`, `DATABASE_PASS`, `DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_DB`, `DATABASE_SCHEMA`, `MIGRATION_USER`, and `MIGRATION_PASS`. `Settings` builds safe URLs internally via SQLAlchemy's `URL.create()` (handling special characters safely) and protects them via `SecretStr`.
- **Environment Variable Overrides:** Operating system environment variables always take precedence over values defined in `.env`.
- **Why `.env` Is Never Committed:** `.env` holds local database credentials and `SECRET_KEY`; `.gitignore` blocks `.env` and `.env.*` while keeping `.env.example` tracked so secrets never enter Git history.
- **Development vs. Production Validation:**
  - `development` and `test` modes allow `DEBUG=true` and local placeholder secrets.
  - Both `development` and `production` reject the PostgreSQL `postgres` superuser in `DATABASE_USER` and `MIGRATION_USER`.
  - `production` mode rejects `DEBUG=true`, placeholder credentials/keys, and weak `SECRET_KEY` values.

---

## 12. Running Tests

Run unit tests (and future integration tests) via `.venv`:

```powershell
# Run all tests discovered under tests/
.\.venv\Scripts\python.exe -m pytest

# Run unit tests only
.\.venv\Scripts\python.exe -m pytest -m unit

# Run PostgreSQL + pgvector integration tests (planned Task 3B/7)
.\.venv\Scripts\python.exe -m pytest -m integration
```

---

## 13. Database & Alembic Migrations Overview

StudyReg AI uses **PostgreSQL 15** with **`pgvector` (`1.0.0`)** inside database `studyreg_ai` and schema `studyreg`, managed via **Alembic** for versioned, reversible schema migrations.

- **What Alembic Does:** Alembic tracks database schema revisions in `studyreg.alembic_version`, generates incremental Python migration scripts from SQLAlchemy 2.x `Base.metadata`, and applies (`upgrade`) or rolls back (`downgrade`) schema changes safely without overwriting regulation data.
- **Role Separation (Least Privilege):**
  - **Migration Role (`MIGRATION_USER` = `studyreg_migrator`):** Owns schema `studyreg` and executes DDL (`CREATE TABLE`, `ALTER TABLE`, `CREATE INDEX`) via Alembic (`settings.get_sqlalchemy_url(for_migration=True)`).
  - **Runtime Role (`DATABASE_USER` = `studyreg_app`):** Used by FastAPI for normal application queries (`SELECT`, `INSERT`, `UPDATE`, `DELETE`) with **no** schema `CREATE` or table ownership privileges.
  - **Security Warning:** **Never** use the PostgreSQL `postgres` superuser account for Alembic migrations or application runtime connections.
- **Generating a Migration (Future Tasks, after ORM models exist):**
  ```powershell
  .\.venv\Scripts\python.exe -m alembic revision --autogenerate -m "describe_change"
  ```
- **Applying Migrations Safely:**
  1. Always inspect the generated script under `alembic/versions/` (and optionally preview SQL via `.\.venv\Scripts\python.exe -m alembic upgrade head --sql`) before touching a database.
  2. Apply migrations using the migration role configured in `.env`:
     ```powershell
     .\.venv\Scripts\python.exe -m alembic upgrade head
     ```
- ORM models (`src/studyreg/models/`) and initial table migrations are **not yet created** in Task 4; only `Base.metadata` and Alembic infrastructure are configured.

---

## 14. Storage Budget Policy (10 GB Maximum)

Because development runs locally within a strict **10 GB** AI project storage budget and 16 GB RAM:

- **Minimal Python Dependencies:** Heavy ML frameworks (e.g., CUDA PyTorch builds, LangChain, LangGraph, RAGAS) are excluded from Phase 0.
- **CPU-First Lightweight Models:** Future embedding and local LLM selections will prioritize compact quantized or CPU-friendly open-source models whose licenses and disk footprints are verified prior to download.
- **Git Hygiene:** `.gitignore` blocks model weights (`*.bin`, `*.safetensors`, `*.gguf`, `*.onnx`, `*.pt`), local PDFs, OCR temporary files, generated page PNGs, caches, and database dumps from entering Git history.

---

## 15. Privacy and GDPR Considerations

- **No Real Credentials in Version Control:** `.env` is excluded via `.gitignore`; only `.env.example` with safe placeholder values is tracked.
- **Local-First Processing:** Zero paid or external cloud LLM APIs are used, preventing student queries or institutional draft regulations from leaving the local machine.
- **Data Minimization:** Planned telemetry and feedback tables will avoid storing student names, email addresses, or *Matrikelnummern*, with query PII scrubbing implemented prior to query logging.

---

## 16. Development Status & Roadmap

### Completed Work (Phase 0, Tasks 1–2 & Task 4 Infrastructure)
- Modular `src/studyreg/` directory layout, Git initialization, `pyproject.toml`, `.env.example`, and `.gitignore`
- Standardized component-based `.env` / `.env.example` and PostgreSQL bootstrap script (`scripts/bootstrap_db.py`)
- Centralized Pydantic Settings (`src/studyreg/config/settings.py`) with `URL.create()`, `SecretStr` redaction, and production guardrails
- Alembic migration infrastructure (`alembic.ini`, `alembic/env.py`, `alembic/script.py.mako`, `src/studyreg/db/base.py`, `src/studyreg/models/__init__.py`) targeting schema `studyreg` with `studyreg_migrator`
- Unit test suites (`tests/unit/test_config.py`, `tests/unit/test_bootstrap_db.py`, `tests/unit/test_alembic_config.py`)

### Planned Work (Not Yet Implemented)
- **Phase 0, Tasks 3B & 5–7:** PostgreSQL runtime session/connectivity verification, ORM schema + initial migration, embedding/LLM/extractor provider interfaces, Golden Evaluation Dataset structure (target ≥ 80 real provision pairs), and integration pytest suite
- **Phase 1 (MVP):** Page-routed PDF/table/OCR ingestion, hybrid semantic + lexical retrieval, grounded synthesis with deterministic citation verification, and Streamlit UI
- **Phase 2:** Multi-regulation cross-reference & amendment (*Änderungssatzung*) reasoning via LangChain/LangGraph
- **Phase 3:** Visual flowchart/diagram enrichment, full bilingual UX, and institutional auth/governance
