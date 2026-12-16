"""CLI runner for idempotent StudyReg AI storage and job reconciliation."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from studyreg.config.settings import get_settings
from studyreg.db.session import create_db_engine, create_session_factory
from studyreg.storage.factory import create_document_storage
from studyreg.worker.reconciliation import ReconciliationService


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser supporting safe `--dry-run` inspection."""
    parser = argparse.ArgumentParser(
        description="Reconcile expired ingestion leases, orphan scratch, and preview generations.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect and report candidates without mutating PostgreSQL or disk.",
    )
    parser.add_argument(
        "--grace-seconds",
        type=int,
        default=None,
        help="Override conservative age threshold in seconds.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Override bounded per-phase batch size.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute one bounded reconciliation pass using configured runtime settings."""
    args = build_parser().parse_args(argv)
    settings = get_settings()
    engine = create_db_engine(settings)
    try:
        session_factory = create_session_factory(engine)
        storage = create_document_storage(settings)
        service = ReconciliationService(
            session_factory=session_factory,
            storage=storage,
            settings=settings,
        )
        report = service.run_once(
            dry_run=args.dry_run,
            grace_seconds=args.grace_seconds,
            batch_size=args.batch_size,
        )
        payload = asdict(report)
        summary = {
            "dry_run": payload["dry_run"],
            "grace_seconds": payload["grace_seconds"],
            "batch_size": payload["batch_size"],
            "expired_jobs_failed": len(payload["expired_jobs_failed"]),
            "expired_jobs_contended": len(payload["expired_jobs_contended"]),
            "scratch_cleaned": len(payload["scratch_cleaned"]),
            "scratch_skipped_active": len(payload["scratch_skipped_active"]),
            "scratch_skipped_grace": len(payload["scratch_skipped_grace"]),
            "scratch_skipped_contended": len(payload["scratch_skipped_contended"]),
            "generations_cleaned": len(payload["generations_cleaned"]),
            "generations_skipped_active": len(payload["generations_skipped_active"]),
            "generations_skipped_grace": len(payload["generations_skipped_grace"]),
            "generations_skipped_contended": len(payload["generations_skipped_contended"]),
            "degraded_documents_detected": len(payload["degraded_documents_detected"]),
            "repair_jobs_scheduled": len(payload["repair_jobs_scheduled"]),
            "upload_intents_reconciled_registered": len(
                payload["upload_intents_reconciled_registered"]
            ),
            "upload_intents_cleaned": len(payload["upload_intents_cleaned"]),
            "staged_uploads_cleaned": len(payload["staged_uploads_cleaned"]),
            "staged_uploads_skipped_grace": len(payload["staged_uploads_skipped_grace"]),
            "staged_uploads_skipped_contended": len(payload["staged_uploads_skipped_contended"]),
            "scratch_examined": payload["scratch_examined"],
            "generations_examined": payload["generations_examined"],
            "committed_docs_examined": payload["committed_docs_examined"],
            "staged_uploads_examined": payload["staged_uploads_examined"],
        }
        print(json.dumps(summary, indent=2))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
