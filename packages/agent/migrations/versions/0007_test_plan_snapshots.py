"""Persist reusable test plans and dependency provenance.

Revision ID: 0007_test_plan_snapshots
Revises: 0006_slack_outbox
"""

import sqlalchemy as sa
from alembic import op

revision = "0007_test_plan_snapshots"
down_revision = "0006_slack_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "test_plan_snapshots",
        sa.Column("run_id", sa.String(), sa.ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("application_id", sa.String(), sa.ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("deployment_id", sa.String(), sa.ForeignKey("application_deployments.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("application_revision", sa.Integer(), nullable=False),
        sa.Column("spec_fingerprint", sa.String(), nullable=False),
        sa.Column("surface_fingerprint", sa.String(), nullable=False),
        sa.Column("surface_complete", sa.Boolean(), nullable=False),
        sa.Column("plan_schema_version", sa.Integer(), nullable=False),
        sa.Column("test_cases", sa.JSON(), nullable=False),
        sa.Column("dependency_provenance", sa.JSON(), nullable=False),
        sa.Column("dependencies_complete", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_test_plan_snapshots_app_created", "test_plan_snapshots", ["application_id", "created_at"],
    )


def downgrade() -> None:
    raise RuntimeError("Test-plan history is forward-only")
