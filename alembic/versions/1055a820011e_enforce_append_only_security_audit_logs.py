"""enforce_append_only_security_audit_logs

Revision ID: 1055a820011e
Revises: 8a7fd822fa89
Create Date: 2026-12-16 22:34:04.117594

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1055a820011e"
down_revision: Union[str, Sequence[str], None] = "8a7fd822fa89"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Enforce append-only privileges on studyreg.security_audit_logs for runtime role."""
    op.execute(
        'REVOKE ALL PRIVILEGES ON TABLE "studyreg"."security_audit_logs" FROM "studyreg_app"'
    )
    op.execute(
        'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE "studyreg"."security_audit_logs" FROM PUBLIC'
    )
    op.execute('GRANT SELECT, INSERT ON TABLE "studyreg"."security_audit_logs" TO "studyreg_app"')


def downgrade() -> None:
    """Restore default runtime table privileges on studyreg.security_audit_logs without altering data."""
    op.execute(
        'REVOKE ALL PRIVILEGES ON TABLE "studyreg"."security_audit_logs" FROM "studyreg_app"'
    )
    op.execute(
        'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "studyreg"."security_audit_logs" TO "studyreg_app"'
    )
