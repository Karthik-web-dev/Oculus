from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Repository root: CodeApex/.env
PROJECT_ROOT = Path(__file__).resolve().parents[4]
# Tests set ARGUS_SKIP_DOTENV (tests/conftest.py) so a developer's real .env, with its
# model tiers and API keys, never leaks into test runs; CI has no .env either.
if not os.getenv("ARGUS_SKIP_DOTENV"):
    load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    deployment_mode: str = os.getenv("ARGUS_DEPLOYMENT_MODE", "development").strip().lower()
    artifact_dir: Path = Path(os.getenv("ARGUS_ARTIFACT_DIR", "artifacts"))
    database_url: str = os.getenv("ARGUS_DATABASE_URL", "")
    api_token: str = os.getenv("ARGUS_API_TOKEN", "")
    allowed_domains: tuple[str, ...] = tuple(
        domain.strip().lower()
        for domain in os.getenv(
            "ARGUS_ALLOWED_DOMAINS", "localhost,127.0.0.1"
        ).split(",")
        if domain.strip()
    )
    # Set only when this Oculus instance is intended to test services on private
    # networks (including local fixtures). Public deployments should leave disabled.
    allow_private_targets: bool = os.getenv("ARGUS_ALLOW_PRIVATE_TARGETS", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    redis_url: str = os.getenv("ARGUS_REDIS_URL", "").strip()
    cache_namespace: str = os.getenv("ARGUS_CACHE_NAMESPACE", "argus").strip() or "argus"
    cache_schema_version: int = max(1, int(os.getenv("ARGUS_CACHE_SCHEMA_VERSION", "1")))
    cache_ttl_seconds: int = max(1, int(os.getenv("ARGUS_CACHE_TTL_SECONDS", "300")))
    worker_poll_interval_s: float = max(0.1, float(os.getenv("ARGUS_WORKER_POLL_INTERVAL_S", "1")))
    worker_lease_seconds: int = max(3, int(os.getenv("ARGUS_WORKER_LEASE_SECONDS", "60")))
    slack_webhook_url: str = os.getenv("ARGUS_SLACK_WEBHOOK_URL", "").strip()
    jira_base_url: str = os.getenv("ARGUS_JIRA_BASE_URL", "").strip()
    jira_email: str = os.getenv("ARGUS_JIRA_EMAIL", "").strip()
    jira_api_token: str = os.getenv("ARGUS_JIRA_API_TOKEN", "").strip()
    jira_project_key: str = os.getenv("ARGUS_JIRA_PROJECT_KEY", "").strip()
    jira_issue_type: str = os.getenv("ARGUS_JIRA_ISSUE_TYPE", "Bug").strip() or "Bug"
    jira_webhook_secret: str = os.getenv("ARGUS_JIRA_WEBHOOK_SECRET", "").strip()
    linear_api_key: str = os.getenv("ARGUS_LINEAR_API_KEY", "").strip()
    linear_team_id: str = os.getenv("ARGUS_LINEAR_TEAM_ID", "").strip()
    linear_webhook_secret: str = os.getenv("ARGUS_LINEAR_WEBHOOK_SECRET", "").strip()
    deployment_webhook_secret: str = os.getenv("ARGUS_DEPLOYMENT_WEBHOOK_SECRET", "").strip()
    deployment_webhook_skew_seconds: int = min(3600, max(1, int(os.getenv("ARGUS_DEPLOYMENT_WEBHOOK_SKEW_SECONDS", "300"))))
    browser: str = os.getenv("ARGUS_BROWSER", "chromium")
    # Optional browser-only egress proxy. Production deployments require a
    # connection-boundary proxy so browser DNS checks cannot be rebound later.
    browser_proxy_url: str = os.getenv("ARGUS_BROWSER_PROXY_URL", "").strip()
    # Live-run budget: keeps a demo run to a few minutes instead of hundreds of cases.
    playbook_max_cases: int = int(os.getenv("ARGUS_PLAYBOOK_MAX_CASES", "100"))
    playbook_max_targets_per_check: int = int(os.getenv("ARGUS_PLAYBOOK_MAX_TARGETS_PER_CHECK", "2"))
    # axe-core audits add one browser case per discovered public route and are opt-in.
    accessibility_audit_enabled: bool = os.getenv("ARGUS_ACCESSIBILITY_AUDIT", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    accessibility_audit_max_pages: int = min(50, max(1, int(os.getenv("ARGUS_ACCESSIBILITY_AUDIT_MAX_PAGES", "10"))))
    visual_inspection_enabled: bool = os.getenv("ARGUS_VISUAL_INSPECTION", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    adaptive_cases_enabled: bool = os.getenv("ARGUS_ADAPTIVE_CASES", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    adaptive_max_cases: int = min(3, max(0, int(os.getenv("ARGUS_ADAPTIVE_MAX_CASES", "3"))))
    test_concurrency: int = max(1, int(os.getenv("ARGUS_TEST_CONCURRENCY", "4")))
    # Delay before each step of the case shown in the live view, so humans can follow it.
    demo_step_delay_ms: int = int(os.getenv("ARGUS_DEMO_STEP_DELAY_MS", "350"))
    # C-08 DOM replay: record each case with rrweb for the live view and post-run replay.
    replay_enabled: bool = os.getenv("ARGUS_REPLAY_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
    # Ease a real mouse along a curved path to each pointer target, so the live mirror and
    # replays show the cursor travelling. 0 keeps the old timing (for CI and benchmarks).
    #: Longest wait for a page to settle (no animations, nothing busy, DOM quiet) after
    #: each agent action. A page that never settles costs at most this per step.
    settle_timeout_ms: int = int(os.getenv("ARGUS_SETTLE_TIMEOUT_MS", "2000"))
    # Performance rules (Bug-10): an API answer or an empty page slower than this is reported,
    # and so is the same GET sent at least this many times for one user action.
    slow_response_ms: int = max(1, int(os.getenv("ARGUS_SLOW_RESPONSE_MS", "3000")))
    redundant_requests: int = max(2, int(os.getenv("ARGUS_REDUNDANT_REQUESTS", "3")))
    cursor_glide: bool = os.getenv("ARGUS_CURSOR_GLIDE", "1").strip().lower() not in {"0", "false", "no", "off"}
    replay_max_mb: float = max(0.1, float(os.getenv("ARGUS_REPLAY_MAX_MB", "5")))
    # B-09 flake filter (opt-in): re-run each journey this many times with fresh data
    # before exporting it; any failure quarantines the test and the flake rate is
    # written to metrics.json. Use 20 to report the dossier's flake rate over 20 runs.
    flake_filter_enabled: bool = os.getenv("ARGUS_FLAKE_FILTER", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    flake_attempts: int = max(1, int(os.getenv("ARGUS_FLAKE_ATTEMPTS", "3")))
    # Output tokens per Red Team review. Reasoning models spend part of this thinking before
    # they answer, so it is set well above the ~200 tokens the JSON verdict itself needs.
    # Still capped by ARGUS_MODEL_MAX_TOKENS_PER_CALL.
    red_team_max_tokens: int = max(200, int(os.getenv("ARGUS_RED_TEAM_MAX_TOKENS", "2000")))
    # D-07 safety guard. Destructive controls (delete / pay / send) are blocked unless
    # this is on, and a per-host cap keeps a run from hammering the target.
    allow_destructive: bool = os.getenv("ARGUS_ALLOW_DESTRUCTIVE", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    # Accept self-signed certificates, for https builds of an app on your own machine.
    ignore_https_errors: bool = os.getenv("ARGUS_IGNORE_HTTPS_ERRORS", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    guard_max_actions_per_minute: int = max(1, int(os.getenv("ARGUS_GUARD_MAX_ACTIONS_PER_MINUTE", "600")))

    @property
    def jira_enabled(self) -> bool:
        return all((self.jira_base_url, self.jira_email, self.jira_api_token, self.jira_project_key))

    @property
    def linear_enabled(self) -> bool:
        return bool(self.linear_api_key and self.linear_team_id)


settings = Settings()


def validate_production_configuration(config: Settings = settings) -> None:
    """Fail startup when the production security and durable-store baseline is absent."""
    mode = str(getattr(config, "deployment_mode", "development")).lower()
    if mode not in {"development", "production"}:
        raise RuntimeError("ARGUS_DEPLOYMENT_MODE must be development or production")
    if mode != "production":
        return
    if not str(getattr(config, "api_token", "")).strip():
        raise RuntimeError("ARGUS_API_TOKEN is required in production")
    if len(str(getattr(config, "api_token", "")).strip()) < 32:
        raise RuntimeError("ARGUS_API_TOKEN must contain at least 32 characters in production")
    database_url = str(getattr(config, "database_url", "")).strip()
    if not database_url.startswith(("postgresql://", "postgresql+psycopg://")):
        raise RuntimeError("Production requires a PostgreSQL ARGUS_DATABASE_URL")
    if bool(getattr(config, "allow_private_targets", False)):
        raise RuntimeError("ARGUS_ALLOW_PRIVATE_TARGETS must be disabled in production")
    if not str(getattr(config, "browser_proxy_url", "")).strip():
        raise RuntimeError("ARGUS_BROWSER_PROXY_URL is required in production")
