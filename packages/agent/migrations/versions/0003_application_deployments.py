"""Add application revisions and immutable deployment records.

Revision ID: 0003_application_deployments
Revises: 0002_incremental_scan
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_application_deployments"
down_revision = "0002_incremental_scan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("revision", sa.Integer(), nullable=False, server_default="1"))
    op.create_table(
        "application_deployments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("application_id", sa.String(), sa.ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("deployment_key", sa.String(), nullable=False),
        sa.Column("target_url", sa.Text(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("source_revision", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("application_id", "deployment_key", name="uq_application_deployments_key"),
    )
    op.create_index(
        "ix_application_deployments_app_created",
        "application_deployments",
        ["application_id", "created_at"],
    )
    with op.batch_alter_table("qa_runs") as batch:
        batch.add_column(sa.Column("deployment_id", sa.String(), nullable=True))
        batch.create_foreign_key(
            "fk_qa_runs_deployment_id_application_deployments",
            "application_deployments",
            ["deployment_id"],
            ["id"],
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    raise RuntimeError("Application deployment history is forward-only to protect QA history")
