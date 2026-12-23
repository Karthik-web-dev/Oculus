"""Persist Oculus-to-Jira issue mappings.

Revision ID: 0008_jira_issue_mappings
Revises: 0007_test_plan_snapshots
"""

import sqlalchemy as sa
from alembic import op

revision = "0008_jira_issue_mappings"
down_revision = "0007_test_plan_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "jira_issue_mappings",
        sa.Column("provider", sa.String(), primary_key=True),
        sa.Column("application_id", sa.String(), sa.ForeignKey("applications.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("bug_id", sa.String(), sa.ForeignKey("bugs.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("project_key", sa.String(), nullable=False),
        sa.Column("issue_id", sa.String(), nullable=True),
        sa.Column("issue_key", sa.String(), nullable=True),
        sa.Column("browse_url", sa.Text(), nullable=True),
        sa.Column("create_attempted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("provider", "issue_id", name="uq_jira_issue_mappings_external_id"),
    )
    op.create_index(
        "ix_jira_issue_mappings_application", "jira_issue_mappings", ["application_id", "updated_at"],
    )


def downgrade() -> None:
    raise RuntimeError("Jira issue mapping history is forward-only")
