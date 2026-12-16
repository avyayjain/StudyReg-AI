"""enforce_append_only_security_audit_logs

Revision ID: 1055a820011e
Revises: 8a7fd822fa89
Create Date: 2026-12-16 22:34:04.117594

"""

from collections.abc import Sequence

from alembic import op

from studyreg.config import get_settings
from studyreg.config.settings import IDENTIFIER_PATTERN

# revision identifiers, used by Alembic.
revision: str = "1055a820011e"
down_revision: str | Sequence[str] | None = "8a7fd822fa89"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _resolve_quoted_identifiers() -> tuple[str, str]:
    """Resolve and safely quote the audit table and configured runtime DB role."""
    ctx = op.get_context()
    config = getattr(ctx, "config", None)
    attrs = getattr(config, "attributes", {}) if config is not None else {}

    raw_role = attrs.get("studyreg_runtime_role")
    raw_schema = attrs.get("studyreg_application_schema")
    if not raw_role or not raw_schema:
        settings = get_settings()
        raw_role = raw_role or settings.DATABASE_USER
        raw_schema = raw_schema or settings.DATABASE_SCHEMA

    for label, value in (("runtime role", raw_role), ("application schema", raw_schema)):
        if not isinstance(value, str) or not IDENTIFIER_PATTERN.fullmatch(value):
            raise ValueError(f"Invalid PostgreSQL identifier for {label}.")

    preparer = ctx.dialect.identifier_preparer
    quoted_table = (
        f"{preparer.quote_identifier(raw_schema)}."
        f"{preparer.quote_identifier('security_audit_logs')}"
    )
    quoted_role = preparer.quote_identifier(raw_role)
    return quoted_table, quoted_role


def upgrade() -> None:
    """Enforce append-only privileges on security_audit_logs for configured runtime role."""
    quoted_table, quoted_role = _resolve_quoted_identifiers()
    op.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quoted_table} FROM {quoted_role}")
    op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON TABLE {quoted_table} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT ON TABLE {quoted_table} TO {quoted_role}")


def downgrade() -> None:
    """Restore default runtime privileges on security_audit_logs without altering data."""
    quoted_table, quoted_role = _resolve_quoted_identifiers()
    op.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quoted_table} FROM {quoted_role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {quoted_table} TO {quoted_role}")
