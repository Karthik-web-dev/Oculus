"""Create durable application, run, and defect history tables.

Revision ID: 0001_platform_history
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_platform_history"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "applications",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("target_url", sa.Text(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("spec", sa.Text(), nullable=False),
        sa.Column("critical_paths", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_applications_updated_at", "applications", ["updated_at"])
    op.create_table(
        "qa_runs",
        sa.Column("run_id", sa.String(), primary_key=True),
        sa.Column("application_id", sa.String(), sa.ForeignKey("applications.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("target_url", sa.Text(), nullable=False),
        sa.Column("spec", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False, server_default="real"),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_qa_runs_application_created", "qa_runs", ["application_id", "created_at"])
    op.create_index("ix_qa_runs_status", "qa_runs", ["status"])
    op.create_table(
        "bugs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("application_id", sa.String(), sa.ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("fingerprint_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("severity", sa.String(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("category", sa.String(), nullable=False),
        sa.Column("oracle_id", sa.String(), nullable=True),
        sa.Column("expected", sa.Text(), nullable=False),
        sa.Column("actual", sa.Text(), nullable=False),
        sa.Column("affected_paths", sa.JSON(), nullable=False),
        sa.Column("first_detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("occurrence_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("application_id", "fingerprint", name="uq_bugs_application_fingerprint"),
    )
    op.create_index("ix_bugs_application_status_severity", "bugs", ["application_id", "status", "severity"])
    op.create_index("ix_bugs_last_detected", "bugs", ["last_detected_at"])
    op.create_table(
        "bug_occurrences",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("bug_id", sa.String(), sa.ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("run_id", sa.String(), sa.ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("report_id", sa.String(), nullable=False),
        sa.Column("evidence_path", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("bug_id", "run_id", name="uq_bug_occurrences_bug_run"),
    )
    op.create_index("ix_bug_occurrences_run", "bug_occurrences", ["run_id"])
    op.create_table(
        "bug_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("bug_id", sa.String(), sa.ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("old_status", sa.String(), nullable=True),
        sa.Column("new_status", sa.String(), nullable=True),
        sa.Column("run_id", sa.String(), sa.ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_bug_events_bug_created", "bug_events", ["bug_id", "created_at"])


def downgrade() -> None:
    raise RuntimeError("Platform history migration is forward-only to protect QA history")
