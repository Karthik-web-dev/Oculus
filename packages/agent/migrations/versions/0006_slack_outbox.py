"""Add transactional integration outbox for Slack delivery.

Revision ID: 0006_slack_outbox
Revises: 0005_bug_verifications
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_slack_outbox"
down_revision = "0005_bug_verifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "integration_outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("application_id", sa.String(), sa.ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("bug_id", sa.String(), sa.ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("event_id", sa.String(), sa.ForeignKey("bug_events.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=False, unique=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_by", sa.String(), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_integration_outbox_claim", "integration_outbox",
        ["provider", "status", "available_at", "locked_until"],
    )


def downgrade() -> None:
    raise RuntimeError("Integration outbox history is forward-only")
