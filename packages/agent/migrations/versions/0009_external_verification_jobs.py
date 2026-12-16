"""Durable inbound issue events and external fix-verification jobs.

Revision ID: 0009_external_verification_jobs
Revises: 0008_jira_issue_mappings
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_external_verification_jobs"
down_revision = "0008_jira_issue_mappings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "integration_outbox",
        sa.Column("manual_retry_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "integration_outbox",
        sa.Column("total_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "integration_webhook_events",
        sa.Column("provider", sa.String(), primary_key=True),
        sa.Column("delivery_id", sa.String(), primary_key=True),
        sa.Column("payload_sha256", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("verification_id", sa.String(), sa.ForeignKey("bug_verifications.id", ondelete="RESTRICT")),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_integration_webhook_events_received", "integration_webhook_events", ["provider", "received_at"],
    )
    op.create_table(
        "verification_jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("verification_id", sa.String(), sa.ForeignKey("bug_verifications.id", ondelete="RESTRICT"),
                  nullable=False, unique=True),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("delivery_id", sa.String(), nullable=False),
        sa.Column("bug_id", sa.String(), sa.ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("deployment_id", sa.String(), sa.ForeignKey("application_deployments.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("run_id", sa.String(), sa.ForeignKey("qa_runs.run_id", ondelete="RESTRICT")),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_by", sa.String()),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["provider", "delivery_id"],
            ["integration_webhook_events.provider", "integration_webhook_events.delivery_id"],
            ondelete="RESTRICT",
        ),
    )
    op.create_index("ix_verification_jobs_claim", "verification_jobs", ["status", "available_at", "locked_until"])


def downgrade() -> None:
    raise RuntimeError("External verification and delivery retry history is forward-only")
