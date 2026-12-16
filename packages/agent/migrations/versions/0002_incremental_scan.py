"""Add scan mode and persisted UI surface fingerprints.

Revision ID: 0002_incremental_scan
Revises: 0001_platform_history
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_incremental_scan"
down_revision = "0001_platform_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("qa_runs", sa.Column("scan_mode", sa.String(), nullable=False, server_default="full"))
    op.create_table(
        "surface_snapshots",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("application_id", sa.String(), sa.ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("run_id", sa.String(), sa.ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("surface_key", sa.String(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("fingerprint_version", sa.Integer(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("application_id", "run_id", "surface_key", name="uq_surface_snapshots_app_run_surface"),
    )
    op.create_index(
        "ix_surface_snapshots_app_surface_time",
        "surface_snapshots",
        ["application_id", "surface_key", "observed_at"],
    )


def downgrade() -> None:
    raise RuntimeError("Platform history migration is forward-only to protect QA history")
