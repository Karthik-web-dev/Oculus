"""Relational platform metadata shared by the API and worker processes.

Large run evidence stays in the existing artifact tree. This schema stores identity,
status and references so the platform can query durable history without copying videos
or traces into the database.
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

metadata = MetaData()

applications = Table(
    "applications",
    metadata,
    Column("id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("target_url", Text, nullable=False),
    Column("environment", String, nullable=False),
    Column("spec", Text, nullable=False),
    Column("critical_paths", JSON, nullable=False),
    Column("revision", Integer, nullable=False, default=1),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_applications_updated_at", "updated_at"),
)

application_deployments = Table(
    "application_deployments",
    metadata,
    Column("id", String, primary_key=True),
    Column("application_id", String, ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
    Column("deployment_key", String, nullable=False),
    Column("target_url", Text, nullable=False),
    Column("environment", String, nullable=False),
    Column("source_revision", String, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("application_id", "deployment_key", name="uq_application_deployments_key"),
    Index("ix_application_deployments_app_created", "application_id", "created_at"),
)

runs = Table(
    "qa_runs",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("application_id", String, ForeignKey("applications.id", ondelete="RESTRICT"), nullable=True),
    Column("deployment_id", String, ForeignKey("application_deployments.id", ondelete="RESTRICT"), nullable=True),
    Column("target_url", Text, nullable=False),
    Column("spec", Text, nullable=False),
    Column("mode", String, nullable=False, default="real"),
    Column("scan_mode", String, nullable=False, default="full"),
    Column("status", String, nullable=False),
    Column("error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_qa_runs_application_created", "application_id", "created_at"),
    Index("ix_qa_runs_status", "status"),
)

run_jobs = Table(
    "run_jobs",
    metadata,
    Column("run_id", String, ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), primary_key=True),
    Column("payload", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("max_attempts", Integer, nullable=False, default=3),
    Column("available_at", DateTime(timezone=True), nullable=False),
    Column("locked_by", String, nullable=True),
    Column("locked_until", DateTime(timezone=True), nullable=True),
    Column("trigger_key", String, nullable=True, unique=True),
    Column("last_error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_run_jobs_claim", "status", "available_at", "locked_until"),
)

schedules = Table(
    "schedules",
    metadata,
    Column("id", String, primary_key=True),
    Column("application_id", String, ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
    Column("interval_seconds", Integer, nullable=False),
    Column("timezone", String, nullable=False),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("next_run_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_schedules_due", "enabled", "next_run_at"),
)

bug_verifications = Table(
    "bug_verifications",
    metadata,
    Column("id", String, primary_key=True),
    Column("bug_id", String, ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
    Column("deployment_id", String, ForeignKey("application_deployments.id", ondelete="RESTRICT"), nullable=True),
    Column("run_id", String, ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=True),
    Column("status", String, nullable=False),
    Column("repro_path", Text, nullable=True),
    Column("output_tail", Text, nullable=False),
    Column("occurrence_count_at_start", Integer, nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Index("ix_bug_verifications_bug_started", "bug_id", "started_at"),
)

integration_outbox = Table(
    "integration_outbox",
    metadata,
    Column("id", String, primary_key=True),
    Column("provider", String, nullable=False),
    Column("application_id", String, ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
    Column("bug_id", String, ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
    Column("event_id", String, ForeignKey("bug_events.id", ondelete="RESTRICT"), nullable=False),
    Column("dedupe_key", String, nullable=False, unique=True),
    Column("payload", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("max_attempts", Integer, nullable=False, default=10),
    Column("total_attempts", Integer, nullable=False, default=0),
    Column("manual_retry_count", Integer, nullable=False, default=0),
    Column("available_at", DateTime(timezone=True), nullable=False),
    Column("locked_by", String, nullable=True),
    Column("locked_until", DateTime(timezone=True), nullable=True),
    Column("last_error", Text, nullable=True),
    Column("delivered_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_integration_outbox_claim", "provider", "status", "available_at", "locked_until"),
)

integration_webhook_events = Table(
    "integration_webhook_events",
    metadata,
    Column("provider", String, primary_key=True),
    Column("delivery_id", String, primary_key=True),
    Column("payload_sha256", String, nullable=False),
    Column("status", String, nullable=False),
    Column("verification_id", String, ForeignKey("bug_verifications.id", ondelete="RESTRICT"), nullable=True),
    Column("received_at", DateTime(timezone=True), nullable=False),
    Column("processed_at", DateTime(timezone=True), nullable=True),
    Index("ix_integration_webhook_events_received", "provider", "received_at"),
)

verification_jobs = Table(
    "verification_jobs",
    metadata,
    Column("id", String, primary_key=True),
    Column("verification_id", String, ForeignKey("bug_verifications.id", ondelete="RESTRICT"), nullable=False, unique=True),
    Column("provider", String, nullable=False),
    Column("delivery_id", String, nullable=False),
    Column("bug_id", String, ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
    Column("deployment_id", String, ForeignKey("application_deployments.id", ondelete="RESTRICT"), nullable=False),
    Column("run_id", String, ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=True),
    Column("status", String, nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("max_attempts", Integer, nullable=False, default=3),
    Column("available_at", DateTime(timezone=True), nullable=False),
    Column("locked_by", String, nullable=True),
    Column("locked_until", DateTime(timezone=True), nullable=True),
    Column("last_error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["provider", "delivery_id"],
        ["integration_webhook_events.provider", "integration_webhook_events.delivery_id"],
        ondelete="RESTRICT",
    ),
    Index("ix_verification_jobs_claim", "status", "available_at", "locked_until"),
)

jira_issue_mappings = Table(
    "jira_issue_mappings",
    metadata,
    Column("provider", String, primary_key=True),
    Column("application_id", String, ForeignKey("applications.id", ondelete="RESTRICT"), primary_key=True),
    Column("bug_id", String, ForeignKey("bugs.id", ondelete="RESTRICT"), primary_key=True),
    Column("project_key", String, nullable=False),
    Column("issue_id", String, nullable=True),
    Column("issue_key", String, nullable=True),
    Column("browse_url", Text, nullable=True),
    Column("create_attempted", Boolean, nullable=False, default=False),
    Column("state", String, nullable=False),
    Column("last_error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("last_synced_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("provider", "issue_id", name="uq_jira_issue_mappings_external_id"),
    Index("ix_jira_issue_mappings_application", "application_id", "updated_at"),
)

bugs = Table(
    "bugs",
    metadata,
    Column("id", String, primary_key=True),
    Column("application_id", String, ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
    Column("fingerprint", String, nullable=False),
    Column("fingerprint_version", Integer, nullable=False),
    Column("status", String, nullable=False),
    Column("severity", String, nullable=False),
    Column("title", Text, nullable=False),
    Column("category", String, nullable=False),
    Column("oracle_id", String, nullable=True),
    Column("expected", Text, nullable=False),
    Column("actual", Text, nullable=False),
    Column("affected_paths", JSON, nullable=False),
    Column("first_detected_at", DateTime(timezone=True), nullable=False),
    Column("last_detected_at", DateTime(timezone=True), nullable=False),
    Column("last_verified_at", DateTime(timezone=True), nullable=True),
    Column("occurrence_count", Integer, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("application_id", "fingerprint", name="uq_bugs_application_fingerprint"),
    Index("ix_bugs_application_status_severity", "application_id", "status", "severity"),
    Index("ix_bugs_last_detected", "last_detected_at"),
)

bug_occurrences = Table(
    "bug_occurrences",
    metadata,
    Column("id", String, primary_key=True),
    Column("bug_id", String, ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
    Column("run_id", String, ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=False),
    Column("report_id", String, nullable=False),
    Column("evidence_path", Text, nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("bug_id", "run_id", name="uq_bug_occurrences_bug_run"),
    Index("ix_bug_occurrences_run", "run_id"),
)

bug_events = Table(
    "bug_events",
    metadata,
    Column("id", String, primary_key=True),
    Column("bug_id", String, ForeignKey("bugs.id", ondelete="RESTRICT"), nullable=False),
    Column("event_type", String, nullable=False),
    Column("old_status", String, nullable=True),
    Column("new_status", String, nullable=True),
    Column("run_id", String, ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=True),
    Column("payload", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_bug_events_bug_created", "bug_id", "created_at"),
)

surface_snapshots = Table(
    "surface_snapshots",
    metadata,
    Column("id", String, primary_key=True),
    Column("application_id", String, ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
    Column("run_id", String, ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), nullable=False),
    Column("surface_key", String, nullable=False),
    Column("fingerprint", String, nullable=False),
    Column("fingerprint_version", Integer, nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("application_id", "run_id", "surface_key", name="uq_surface_snapshots_app_run_surface"),
    Index("ix_surface_snapshots_app_surface_time", "application_id", "surface_key", "observed_at"),
)

test_plan_snapshots = Table(
    "test_plan_snapshots",
    metadata,
    Column("run_id", String, ForeignKey("qa_runs.run_id", ondelete="RESTRICT"), primary_key=True),
    Column("application_id", String, ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False),
    Column("deployment_id", String, ForeignKey("application_deployments.id", ondelete="RESTRICT"), nullable=True),
    Column("application_revision", Integer, nullable=False),
    Column("spec_fingerprint", String, nullable=False),
    Column("surface_fingerprint", String, nullable=False),
    Column("surface_complete", Boolean, nullable=False),
    Column("plan_schema_version", Integer, nullable=False),
    Column("test_cases", JSON, nullable=False),
    Column("dependency_provenance", JSON, nullable=False),
    Column("dependencies_complete", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_test_plan_snapshots_app_created", "application_id", "created_at"),
)
