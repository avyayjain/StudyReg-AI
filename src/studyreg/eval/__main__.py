"""Reproducible CLI entry point: `python -m studyreg.eval <command>`."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from studyreg.config import get_settings
from studyreg.db.session import db_session
from studyreg.eval.corpus import load_corpus_registry
from studyreg.eval.corpus_import import (
    audit_dataset_readiness,
    inspect_local_pdf_artifact,
    load_source_mappings,
)
from studyreg.eval.dataset import load_golden_dataset
from studyreg.eval.qa_runner import QAEvaluationRunner
from studyreg.eval.readiness import inspect_runtime_readiness
from studyreg.eval.reporting import (
    build_evaluation_report,
    load_and_render_report,
    write_evaluation_report,
)
from studyreg.eval.retrieval_runner import RetrievalEvaluationRunner
from studyreg.models.enums import MembershipStatus, ProgramMembershipRole
from studyreg.providers.factory import create_embedding_provider
from studyreg.providers.llm.mock import MockLLMClient
from studyreg.qa.provider import LLMAnswerGenerationProvider, MockAnswerGenerationProvider
from studyreg.qa.service import QuestionAnsweringService
from studyreg.retrieval.factory import (
    create_hybrid_retriever,
    create_pgvector_retriever,
    create_reranker,
    create_scoped_bm25_retriever,
)
from studyreg.security.principals import HumanPrincipal, ProgramMembershipGrant


def _build_eval_principal(
    *,
    dataset_institution_id: uuid.UUID,
    program_ids: tuple[uuid.UUID, ...],
    role: str,
    user_id: uuid.UUID | None,
) -> HumanPrincipal:
    now = datetime.now(UTC)
    member_role = (
        ProgramMembershipRole.COORDINATOR
        if role == "program_coordinator"
        else ProgramMembershipRole.STUDENT
    )
    grants = tuple(
        ProgramMembershipGrant(
            study_program_id=pid,
            institution_id=dataset_institution_id,
            role=member_role,
            status=MembershipStatus.ACTIVE,
            granted_at=now,
            expires_at=now + timedelta(hours=1),
        )
        for pid in program_ids
    )
    return HumanPrincipal(
        user_id=user_id or uuid.UUID("00000000-0000-0000-0000-000000000001"),
        issuer="https://eval.studyreg.local",
        external_subject="eval-runner",
        global_role=None,
        is_active=True,
        memberships=grants,
        token_expires_at=now + timedelta(hours=1),
    )


def _cmd_validate_dataset(args: argparse.Namespace) -> int:
    try:
        dataset, fingerprint = load_golden_dataset(Path(args.dataset_dir))
    except (FileNotFoundError, ValueError) as exc:
        print(f"Dataset validation failed: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "status": "valid",
                "dataset_version": dataset.dataset_version,
                "fingerprint": fingerprint,
                "case_count": len(dataset.cases),
                "is_synthetic_example": dataset.is_synthetic_example,
            },
            indent=2,
        )
    )
    return 0


def _cmd_runtime_readiness(args: argparse.Namespace) -> int:
    settings = get_settings()
    rows = inspect_runtime_readiness(settings)
    report = build_evaluation_report(
        run_id=args.run_id,
        providers={
            "embedding": settings.EMBEDDING_PROVIDER,
            "reranker": settings.RERANKER_PROVIDER,
            "llm": settings.LLM_PROVIDER,
        },
        runtime_readiness=rows,
    )
    json_path, md_path = write_evaluation_report(report, Path(args.output_dir))
    print(
        json.dumps(
            {
                "run_id": report.run_id,
                "report_json": str(json_path),
                "report_md": str(md_path),
                "components": report.runtime_readiness,
            },
            indent=2,
        )
    )
    return 0


def _cmd_run_retrieval(args: argparse.Namespace) -> int:
    dataset, fingerprint = load_golden_dataset(Path(args.dataset_dir))
    settings = get_settings()
    emb_provider = create_embedding_provider(settings)
    bm25 = create_scoped_bm25_retriever()
    vec = create_pgvector_retriever(model_name=settings.EMBEDDING_MODEL)
    reranker = create_reranker(settings)
    readiness = inspect_runtime_readiness(settings)

    institution_id = dataset.cases[0].institution_id
    program_ids = tuple({c.study_program_id for c in dataset.cases})
    principal = _build_eval_principal(
        dataset_institution_id=institution_id,
        program_ids=program_ids,
        role=args.role,
        user_id=uuid.UUID(args.user_id) if args.user_id else None,
    )
    runner = RetrievalEvaluationRunner(
        embedding_provider=emb_provider,
        bm25_retriever=bm25,
        vector_retriever=vec,
        reranker=reranker,
        rrf_k=settings.RRF_K,
        bm25_top_k=settings.BM25_TOP_K,
        vector_top_k=settings.VECTOR_TOP_K,
        rerank_candidate_limit=settings.RERANK_CANDIDATE_LIMIT,
        final_context_top_k=settings.FINAL_CONTEXT_TOP_K,
    )
    with db_session() as session:
        summaries, cases = runner.evaluate(session, principal=principal, dataset=dataset)

    real_inf = (
        settings.EMBEDDING_PROVIDER == "local"
        and settings.RERANKER_PROVIDER == "local"
        and all(r.model_files_available for r in readiness[:2])
    )
    report = build_evaluation_report(
        run_id=args.run_id,
        dataset=dataset,
        dataset_fingerprint=fingerprint,
        providers={
            "embedding": f"{emb_provider.provider_id}:{emb_provider.model_id}",
            "reranker": f"{settings.RERANKER_PROVIDER}:{settings.RERANKER_MODEL}",
        },
        configuration={
            "rrf_k": settings.RRF_K,
            "bm25_top_k": settings.BM25_TOP_K,
            "vector_top_k": settings.VECTOR_TOP_K,
            "final_context_top_k": settings.FINAL_CONTEXT_TOP_K,
        },
        retrieval_summaries=summaries,
        retrieval_cases=cases,
        runtime_readiness=readiness,
        real_inference_active=real_inf,
    )
    json_path, md_path = write_evaluation_report(report, Path(args.output_dir))
    print(json.dumps({"run_id": report.run_id, "json": str(json_path), "md": str(md_path)}))
    return 0


def _cmd_run_qa(args: argparse.Namespace) -> int:
    dataset, fingerprint = load_golden_dataset(Path(args.dataset_dir))
    settings = get_settings()
    emb_provider = create_embedding_provider(settings)
    retriever = create_hybrid_retriever(settings)
    answer_provider = (
        MockAnswerGenerationProvider()
        if settings.LLM_PROVIDER == "mock"
        else LLMAnswerGenerationProvider(MockLLMClient())
    )
    qa_service = QuestionAnsweringService(
        embedding_provider=emb_provider,
        retriever=retriever,
        answer_provider=answer_provider,
    )
    readiness = inspect_runtime_readiness(settings)
    institution_id = dataset.cases[0].institution_id
    program_ids = tuple({c.study_program_id for c in dataset.cases})
    principal = _build_eval_principal(
        dataset_institution_id=institution_id,
        program_ids=program_ids,
        role=args.role,
        user_id=uuid.UUID(args.user_id) if args.user_id else None,
    )
    runner = QAEvaluationRunner(qa_service=qa_service)
    with db_session() as session:
        qa_summary, qa_cases = runner.evaluate(session, principal=principal, dataset=dataset)

    report = build_evaluation_report(
        run_id=args.run_id,
        dataset=dataset,
        dataset_fingerprint=fingerprint,
        providers={
            "embedding": f"{emb_provider.provider_id}:{emb_provider.model_id}",
            "reranker": f"{settings.RERANKER_PROVIDER}:{settings.RERANKER_MODEL}",
            "answer_provider": f"{answer_provider.provider_id}:{answer_provider.model_id}",
        },
        qa_summary=qa_summary,
        qa_cases=qa_cases,
        runtime_readiness=readiness,
        real_inference_active=False,
    )
    json_path, md_path = write_evaluation_report(report, Path(args.output_dir))
    print(json.dumps({"run_id": report.run_id, "json": str(json_path), "md": str(md_path)}))
    return 0


def _cmd_validate_corpus(args: argparse.Namespace) -> int:
    corpus_root = Path(args.corpus_root) if args.corpus_root else None
    try:
        registry, report = load_corpus_registry(Path(args.registry), corpus_root=corpus_root)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Corpus registry validation failed: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "status": "valid" if report.is_valid else "invalid",
                "registry_name": registry.registry_name,
                "registry_version": registry.registry_version,
                "is_template": registry.is_template,
                "fingerprint": report.fingerprint,
                "source_count": report.source_count,
                "error_count": len(report.errors),
                "warning_count": len(report.warnings),
                "errors": [asdict(e) for e in report.errors],
                "warnings": [asdict(w) for w in report.warnings],
            },
            indent=2,
        )
    )
    return 0 if report.is_valid else 1


def _cmd_inspect_pdf(args: argparse.Namespace) -> int:
    try:
        info = inspect_local_pdf_artifact(Path(args.path), corpus_root=Path(args.corpus_root))
    except (FileNotFoundError, ValueError) as exc:
        print(f"PDF inspection failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(info), indent=2))
    return 0 if info.is_pdf_header_valid else 1


def _cmd_audit_dataset(args: argparse.Namespace) -> int:
    try:
        dataset, fingerprint = load_golden_dataset(Path(args.dataset_dir))
        mappings = load_source_mappings(Path(args.mappings)) if args.mappings else None
        audit = audit_dataset_readiness(dataset, mappings=mappings, dev_ratio=args.dev_ratio)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Dataset readiness audit failed: {exc}", file=sys.stderr)
        return 1
    payload = asdict(audit)
    payload["dataset_fingerprint"] = fingerprint
    print(json.dumps(payload, indent=2))
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    json_path, md_path = load_and_render_report(args.run_id, Path(args.output_dir))
    print(json.dumps({"run_id": args.run_id, "json": str(json_path), "md": str(md_path)}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m studyreg.eval")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate-dataset", help="Validate a golden dataset directory or file.")
    p_val.add_argument("--dataset-dir", required=True, help="Path to dataset dir or JSON file.")

    p_corp = sub.add_parser("validate-corpus", help="Validate a corpus source registry offline.")
    p_corp.add_argument("--registry", required=True, help="Path to source registry JSON file.")
    p_corp.add_argument("--corpus-root", default=None, help="Root dir for local relative paths.")

    p_pdf = sub.add_parser("inspect-pdf", help="Inspect a manually downloaded local PDF offline.")
    p_pdf.add_argument("--path", required=True, help="Path to local PDF file.")
    p_pdf.add_argument("--corpus-root", default="eval/corpus", help="Root corpus directory.")

    p_aud = sub.add_parser("audit-dataset", help="Audit provenance tiers, mappings, and splits.")
    p_aud.add_argument("--dataset-dir", required=True, help="Path to dataset dir or JSON file.")
    p_aud.add_argument("--mappings", default=None, help="Optional source_mappings.json file.")
    p_aud.add_argument("--dev-ratio", type=float, default=0.4, help="Fraction assigned to dev.")

    p_ready = sub.add_parser("runtime-readiness", help="Inspect local model runtime readiness.")
    p_ready.add_argument("--output-dir", default="eval/outputs", help="Artifact output directory.")
    p_ready.add_argument("--run-id", default=None, help="Optional run identifier.")

    p_ret = sub.add_parser("run-retrieval", help="Run 4-mode retrieval evaluation.")
    p_ret.add_argument("--dataset-dir", required=True, help="Path to dataset dir or JSON file.")
    p_ret.add_argument("--output-dir", default="eval/outputs", help="Artifact output directory.")
    p_ret.add_argument("--run-id", default=None, help="Optional run identifier.")
    p_ret.add_argument("--user-id", default=None, help="Optional caller UUID.")
    p_ret.add_argument(
        "--role",
        default="student",
        choices=("student", "program_coordinator", "admin"),
        help="Caller role for retrieval scope.",
    )

    p_qa = sub.add_parser("run-qa", help="Run end-to-end Q&A evaluation.")
    p_qa.add_argument("--dataset-dir", required=True, help="Path to dataset dir or JSON file.")
    p_qa.add_argument("--output-dir", default="eval/outputs", help="Artifact output directory.")
    p_qa.add_argument("--run-id", default=None, help="Optional run identifier.")
    p_qa.add_argument("--user-id", default=None, help="Optional caller UUID.")
    p_qa.add_argument(
        "--role",
        default="student",
        choices=("student", "program_coordinator", "admin"),
        help="Caller role for Q&A scope.",
    )

    p_rep = sub.add_parser("report", help="Re-render Markdown report from saved run JSON.")
    p_rep.add_argument("--run-id", required=True, help="Run identifier under output-dir.")
    p_rep.add_argument("--output-dir", default="eval/outputs", help="Artifact output directory.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "validate-dataset":
        return _cmd_validate_dataset(args)
    if args.command == "validate-corpus":
        return _cmd_validate_corpus(args)
    if args.command == "inspect-pdf":
        return _cmd_inspect_pdf(args)
    if args.command == "audit-dataset":
        return _cmd_audit_dataset(args)
    if args.command == "runtime-readiness":
        return _cmd_runtime_readiness(args)
    if args.command == "run-retrieval":
        return _cmd_run_retrieval(args)
    if args.command == "run-qa":
        return _cmd_run_qa(args)
    if args.command == "report":
        return _cmd_report(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
