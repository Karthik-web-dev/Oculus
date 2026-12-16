"""Persist repro verification attempts and evidence-based lifecycle transitions.

Revision ID: 0005_bug_verifications
Revises: 0004_durable_jobs_and_schedules
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_bug_verifications"
down_revision = "0004_durable_jobs_and_schedules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bug_verifications",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("bug_id", sa.String(), sa.ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("deployment_id", sa.String(), sa.ForeignKey("application_deployments.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("run_id", sa.String(), sa.ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("repro_path", sa.Text(), nullable=True),
        sa.Column("output_tail", sa.Text(), nullable=False),
        sa.Column("occurrence_count_at_start", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_bug_verifications_bug_started", "bug_verifications", ["bug_id", "started_at"])


def downgrade() -> None:
    raise RuntimeError("Bug verification audit history is forward-only")
