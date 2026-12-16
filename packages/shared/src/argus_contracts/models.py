from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)


class Step(ContractModel):
    action: Literal[
        "goto", "click", "fill", "hover", "wait", "assert", "press", "type_text",
        "double_click", "back", "reload", "set_viewport", "set_offline", "throttle_network",
        "assert_no_broken_images", "assert_internal_links", "assert_no_console_errors",
        "assert_invalid", "assert_password_masked", "assert_value_length",
        "assert_numeric_value", "assert_input_value", "assert_no_new_console_errors",
        "assert_no_unsafe_markup", "assert_empty_state", "assert_no_text_overflow",
        "assert_named_control", "assert_pagination_boundaries", "assert_protected_route",
        "assert_idor_isolation", "assert_sort_stability", "assert_numeric_boundary",
        "assert_double_submit", "assert_mobile_layout", "assert_back_mid_flow",
        "assert_refresh_mid_flow", "assert_keyboard_submit", "assert_empty_action_rejected",
        "assert_no_open_redirect", "assert_csrf_protected", "assert_session_invalidated",
        "assert_input_rejected", "assert_text_preserved",
        "assert_draft_kept", "assert_inputs_kept", "assert_all_errors_shown", "assert_optional_submits",
        "assert_offline_feedback", "assert_slow_submit",
        "assert_sort_order", "assert_sort_repeatable", "assert_page_beyond_last", "assert_pages_distinct",
        "assert_large_page", "assert_filter_resets_page", "assert_stale_row_action", "assert_long_name_layout", "assert_unique_ids",
        "assert_accessibility",
        "assert_control_responds", "assert_missing_page_explained", "assert_single_submit",
        "assert_keyboard_operable", "assert_refresh_consistent", "assert_row_identity", "assert_threshold_message",
    ]
    locator: str = ""
    value: str | None = None
    timeout_ms: int = Field(default=10000, gt=0, le=120000)


class TestCase(ContractModel):
    id: str = Field(min_length=1)
    journey: str = Field(min_length=1)
    description: str = Field(min_length=1)
    steps: list[Step] = Field(default_factory=list)
    expected: str = ""
    claim_ids: list[str] = Field(default_factory=list)
    category: Literal["journey", "edge_case", "security"] = "journey"
    source: Literal["spec", "playbook"] = "spec"
    dependency_surfaces: list[str] = Field(default_factory=list)
    dependencies_complete: bool = False
    profile_id: str | None = Field(default=None, min_length=1, max_length=40)
    browser: Literal["chromium", "firefox", "webkit"] | None = None
    viewport: dict[str, int] | None = None
    device_preset: Literal[
        "Desktop Chrome", "Desktop Firefox", "Desktop Safari", "iPhone 13", "Pixel 7",
    ] | None = None
    auth_role_id: str | None = Field(default=None, min_length=1, max_length=40)

    @field_validator("viewport")
    @classmethod
    def validate_viewport(cls, value: dict[str, int] | None) -> dict[str, int] | None:
        if value is None:
            return None
        if set(value) != {"width", "height"}:
            raise ValueError("viewport must contain exactly width and height")
        if not 320 <= value["width"] <= 3840 or not 240 <= value["height"] <= 2160:
            raise ValueError("viewport dimensions are outside supported bounds")
        return value


class SpecClaim(ContractModel):
    id: str = Field(min_length=1)
    statement: str = Field(min_length=1)
    priority: Literal["critical", "high", "normal", "low"] = "normal"
    journey_ids: list[str] = Field(default_factory=list)


class SpecEntity(ContractModel):
    name: str = Field(min_length=1)
    description: str = ""
    fields: list[str] = Field(default_factory=list)


class ValidationRule(ContractModel):
    field: str = Field(min_length=1)
    rule: str = Field(min_length=1)
    message: str | None = None


class Spec(ContractModel):
    description: str = Field(min_length=1)
    journeys: list[TestCase] = Field(default_factory=list)
    claims: list[SpecClaim] = Field(default_factory=list)
    entities: list[SpecEntity] = Field(default_factory=list)
    validation_rules: list[ValidationRule] = Field(default_factory=list)
    auth_requirements: list[str] = Field(default_factory=list)


class BindingResult(ContractModel):
    """Case-level result of mapping abstract actions to discovered controls."""

    test_case: TestCase
    verdict: Literal["BOUND", "INCONCLUSIVE"]
    reason: str = ""
    deterministic_steps: list[int] = Field(default_factory=list)
    model_steps: list[int] = Field(default_factory=list)


class ElementCatalogEntry(ContractModel):
    id: str = Field(min_length=1)
    role: str = Field(min_length=1)
    name: str = ""
    state: dict[str, Any] = Field(default_factory=dict)
    semantic_locator: str = Field(min_length=1)
    form_group: str | None = None
    visible: bool
    enabled: bool
    in_viewport: bool


class AppGraphNode(ContractModel):
    """A distinct reachable UI state in a crawled application."""

    id: str = Field(min_length=1)
    url: str = Field(min_length=1)
    signature: str = Field(min_length=1)
    title: str = ""
    accessibility_snapshot: str = ""
    elements: list[ElementCatalogEntry] = Field(default_factory=list)
    authenticated: bool = False
    auth_role_id: str | None = Field(default=None, min_length=1, max_length=40)
    captured: bool = True


class AppGraphEdge(ContractModel):
    """A user action that transitions between two discovered states."""

    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    action: Literal["link", "button"]
    locator: str = Field(min_length=1)


class AppGraph(ContractModel):
    # Keep adjacency required by existing consumers while exposing richer crawl data.
    adjacency: dict[str, list[str]] = Field(default_factory=dict)
    nodes: list[AppGraphNode] = Field(default_factory=list)
    edges: list[AppGraphEdge] = Field(default_factory=list)
    auth_role_status: list[AuthRoleOutcome] = Field(default_factory=list)


class CookieFlags(ContractModel):
    """One Set-Cookie header without its value: only the name and protection flags are saved."""

    name: str
    http_only: bool = False
    secure: bool = False
    same_site: str | None = None


class NetworkEvent(ContractModel):
    url: str
    method: str = "GET"
    status: int | None = Field(default=None, ge=100, le=599)
    failed: bool = False
    timestamp: str | None = None
    step_index: int | None = Field(default=None, ge=0)
    # Optional richer capture for the correlation and invariant oracles (B-06).
    resource_type: str | None = None
    # Order in which responses (or failures) arrived; events themselves are in request order.
    response_seq: int | None = Field(default=None, ge=0)
    # How long the server took to start answering (Bug-10); None when it was not measured.
    duration_ms: int | None = Field(default=None, ge=0)
    request_body: str | None = None
    response_body: str | None = None
    # Browser error text for a failed request, e.g. "net::ERR_ABORTED" when navigation cancelled it.
    failure: str | None = None
    # Passive security checks (Bug-07). Origin of the page that made the request.
    page_origin: str | None = None
    # Main-page documents only: the security headers sent ({} = none; None = not captured).
    response_headers: dict[str, str] | None = None
    # Cookies this response set (not ones it cleared). Values are never recorded.
    set_cookies: list[CookieFlags] = Field(default_factory=list)


class ConsoleEvent(ContractModel):
    level: Literal["debug", "info", "warning", "error"]
    message: str
    timestamp: str | None = None
    step_index: int | None = Field(default=None, ge=0)


class ReproductionResult(ContractModel):
    attempts: int = Field(default=0, ge=0)
    successes: int = Field(default=0, ge=0)
    contexts: list[str] = Field(default_factory=list)


class StepEvidence(ContractModel):
    """Per-step browser captures, with zero-based indexing into Evidence.steps."""

    step_index: int = Field(ge=0)
    screenshot: str | None = None
    element_screenshot: str | None = None
    dom_snapshot: str | None = None


class ReplayInfo(ContractModel):
    """A case's DOM replay (C-08): where it is saved and where each step starts in it."""

    path: str = Field(min_length=1)  # relative to the run directory
    step_offsets_ms: dict[str, int] = Field(default_factory=dict)  # step index -> ms from start
    truncated: bool = False
    fallback: str | None = None  # why the DOM recording is unusable, if it is


class ReplayRef(ContractModel):
    """Where in a case's replay a finding happened."""

    path: str = Field(min_length=1)
    offset_ms: int = Field(ge=0)


class SourceLocation(ContractModel):
    file: str = Field(min_length=1, max_length=260)
    line: int = Field(ge=1, le=10_000_000)
    column: int | None = Field(default=None, ge=0, le=10_000_000)

    @field_validator("file")
    @classmethod
    def validate_relative_file(cls, value: str) -> str:
        normalized = value.replace("\\", "/")
        if normalized.startswith("/") or ":" in normalized or any(part == ".." for part in normalized.split("/")):
            raise ValueError("source location must be relative and cannot traverse directories")
        return normalized


class SourceMapEntry(ContractModel):
    """One pre-resolved generated-to-source line from a deployment source map."""

    bundle_file: str = Field(min_length=1, max_length=260)
    generated_line: int = Field(ge=1, le=10_000_000)
    generated_column: int | None = Field(default=None, ge=0, le=10_000_000)
    source_file: str = Field(min_length=1, max_length=260)
    source_line: int = Field(ge=1, le=10_000_000)
    source_column: int | None = Field(default=None, ge=0, le=10_000_000)

    @field_validator("bundle_file", "source_file")
    @classmethod
    def validate_relative_source_path(cls, value: str) -> str:
        normalized = value.replace("\\", "/")
        if normalized.startswith("/") or ":" in normalized or any(part == ".." for part in normalized.split("/")):
            raise ValueError("source-map paths must be relative and cannot traverse directories")
        return normalized


class SourceMapManifest(ContractModel):
    deployment_id: str = Field(min_length=1, max_length=120)
    source_revision: str = Field(min_length=1, max_length=160)
    entries: list[SourceMapEntry] = Field(min_length=1, max_length=5000)


class CausalHypothesis(ContractModel):
    """Evidence-labelled likely cause. It never confirms or files a bug by itself."""

    status: Literal["hypothesis"] = "hypothesis"
    explanation: str = Field(min_length=1, max_length=1000)
    confidence: float = Field(ge=0.0, le=1.0)
    supporting_evidence: list[str] = Field(default_factory=list, max_length=8)
    contradicting_evidence: list[str] = Field(default_factory=list, max_length=8)
    source_location: SourceLocation | None = None
    source_location_status: Literal["unavailable", "matched"] = "unavailable"


class AccessibilityViolation(ContractModel):
    rule_id: str = Field(min_length=1, max_length=120)
    impact: Literal["minor", "moderate", "serious", "critical"] | None = None
    description: str = Field(min_length=1, max_length=400)
    help: str = Field(default="", max_length=300)
    help_url: str | None = Field(default=None, max_length=500)
    tags: list[str] = Field(default_factory=list, max_length=32)
    targets: list[str] = Field(default_factory=list, max_length=20)
    target_count: int = Field(ge=0)


class AccessibilityAudit(ContractModel):
    engine: Literal["axe-core"] = "axe-core"
    engine_version: str = Field(min_length=1, max_length=32)
    page_path: str = Field(min_length=1, max_length=500)
    complete: bool
    duration_ms: int = Field(ge=0)
    violations: list[AccessibilityViolation] = Field(default_factory=list, max_length=200)
    incomplete_rule_ids: list[str] = Field(default_factory=list, max_length=100)
    incomplete_node_count: int = Field(default=0, ge=0)


class Evidence(ContractModel):
    finding_id: str | None = None
    steps: list[Step] = Field(default_factory=list)
    expected: str = ""
    actual: str = ""
    failure_kind: Literal["assertion", "interaction", "timeout", "setup"] | None = None
    failed_step_index: int | None = Field(default=None, ge=0)
    network: list[NetworkEvent] = Field(default_factory=list)
    console: list[ConsoleEvent] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    step_evidence: list[StepEvidence] = Field(default_factory=list)
    accessibility_audits: list[AccessibilityAudit] = Field(default_factory=list)
    profile_id: str | None = Field(default=None, max_length=40)
    browser_engine: Literal["chromium", "firefox", "webkit"] | None = None
    browser_version: str | None = Field(default=None, max_length=64)
    viewport: dict[str, int] | None = None
    device_preset: str | None = Field(default=None, max_length=80)
    dom_snapshot_after: str | None = None
    animation_timeline: list[dict[str, Any]] | None = None
    reproduction: ReproductionResult = Field(default_factory=ReproductionResult)
    trace_path: str | None = None
    video_path: str | None = None
    replay: ReplayInfo | None = None


class Finding(ContractModel):
    id: str = Field(min_length=1)
    oracle_id: str = Field(min_length=1)
    symptom_signature: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    profile_id: str | None = Field(default=None, max_length=40)
    steps: list[Step] = Field(default_factory=list)
    evidence_ref: str = Field(min_length=1)
    expected: str = ""
    actual: str = ""
    affected_paths: list[str] = Field(default_factory=list)
    replay_ref: ReplayRef | None = None


class GateResult(ContractModel):
    finding_id: str = Field(min_length=1)
    verdict: Literal["ACCEPTED", "REJECTED", "FLAKY"]
    attempts: int = Field(ge=0)
    successes: int = Field(ge=0)
    threshold: float = Field(ge=0.0, le=1.0)
    evidence_refs: list[str] = Field(default_factory=list)


class VerificationResult(ContractModel):
    finding_id: str = Field(min_length=1)
    # SKIPPED: deterministic evidence the gate reproduced; no model judgment was needed.
    verdict: Literal["CONFIRMED", "REFUTED", "INCONCLUSIVE", "SKIPPED"]
    attempts: int = Field(default=0, ge=0)
    reason: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class BugReport(ContractModel):
    id: str = Field(min_length=1)
    severity: Literal["P0", "P1", "P2", "P3"]
    title: str = Field(min_length=1)
    category: str = Field(min_length=1)
    # The oracle or playbook check that raised the finding; the benchmark scorer matches on it.
    oracle_id: str | None = None
    # Stable short symptom supplied by the detector. Persistent bug identity prefers
    # this over a generated narrative title, which may change between runs.
    symptom_signature: str = ""
    steps: list[Step] = Field(default_factory=list)
    expected: str
    actual: str
    evidence: Evidence
    playwright_repro_path: str | None = None
    affected_paths: list[str] = Field(default_factory=list)
    verified_by: Literal["red_team", "none"] = "none"
    replay_ref: ReplayRef | None = None
    # Other tests that hit the same bug, one screencast each (empty when only one did).
    also_seen: list[ReplayRef] = Field(default_factory=list)
    causal_hypothesis: CausalHypothesis | None = None


class ManifestBug(ContractModel):
    id: str = Field(min_length=1)
    bug_class: str = Field(alias="class", min_length=1)
    title: str = Field(min_length=1)
    verified: bool = False
    expected_signals: list[str] = Field(default_factory=list)
    affected_journeys: list[str] = Field(default_factory=list)
    severity: Literal["P0", "P1", "P2", "P3"] | None = None


RunEventType = Literal[
      "run_started", "phase_changed", "agent_active", "action", "page_discovered", "selection_update",
    "test_result", "finding_created", "gate_result", "verification_result",
    "bug_reported", "coverage_update", "scoreboard_update", "budget_update",
    "llm_call", "error", "run_completed",
]


class RunEvent(ContractModel):
    id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    agent: str = Field(min_length=1)
    correlation_id: str = Field(min_length=1)
    type: RunEventType
    payload: dict[str, Any] = Field(default_factory=dict)


class TestResult(ContractModel):
    test_id: str = Field(min_length=1)
    verdict: Literal["PASS", "FAIL", "INCONCLUSIVE"]
    evidence: Evidence
    duration_ms: int = Field(ge=0)


class QAState(ContractModel):
    """Runtime state; the documented writer column defines mutation ownership."""

    target_url: HttpUrl | None = None
    spec: Spec | None = None
    app_graph: AppGraph = Field(default_factory=AppGraph)
    discovered_elements: list[ElementCatalogEntry] = Field(default_factory=list)
    test_cases: list[TestCase] = Field(default_factory=list)
    test_results: list[TestResult] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    accepted_findings: list[Finding] = Field(default_factory=list)
    verified_findings: list[Finding] = Field(default_factory=list)
    rejected_findings: list[Finding] = Field(default_factory=list)
    bugs_found: list[BugReport] = Field(default_factory=list)
    coverage: dict[str, float] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    incremental_analysis: dict[str, Any] = Field(default_factory=dict)
    iteration: int = Field(default=0, ge=0)
    complete: bool = False


class RunProfile(ContractModel):
    id: str = Field(min_length=1, max_length=40, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    browser: Literal["chromium", "firefox", "webkit"]
    viewport: dict[str, int] | None = None
    device_preset: Literal[
        "Desktop Chrome", "Desktop Firefox", "Desktop Safari", "iPhone 13", "Pixel 7",
    ] | None = None

    @field_validator("viewport")
    @classmethod
    def validate_viewport(cls, value: dict[str, int] | None) -> dict[str, int] | None:
        if value is None:
            return None
        if set(value) != {"width", "height"}:
            raise ValueError("viewport must contain exactly width and height")
        if not 320 <= value["width"] <= 3840 or not 240 <= value["height"] <= 2160:
            raise ValueError("viewport dimensions are outside supported bounds")
        return value

    @model_validator(mode="after")
    def validate_device_profile(self) -> RunProfile:
        if self.device_preset and self.viewport:
            raise ValueError("device presets define their own viewport")
        required_browser = {
            "Desktop Chrome": "chromium", "Desktop Firefox": "firefox", "Desktop Safari": "webkit",
            "iPhone 13": "webkit", "Pixel 7": "chromium",
        }.get(self.device_preset)
        if required_browser and required_browser != self.browser:
            raise ValueError(f"{self.device_preset} requires the {required_browser} browser engine")
        return self


class AuthRole(ContractModel):
    """A named login flow. Credentials are references resolved only at runtime."""

    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    username_credential: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    password_credential: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    username_locator: str = Field(min_length=1, max_length=300)
    password_locator: str = Field(min_length=1, max_length=300)
    submit_locator: str = Field(min_length=1, max_length=300)
    authenticated_locator: str = Field(min_length=1, max_length=300)


class AuthRoleOutcome(ContractModel):
    role_id: str = Field(min_length=1, max_length=40)
    status: Literal["authenticated", "inconclusive"]
    reason: Literal["", "credential_missing", "login_failed"] = ""

class VisualBaselineIdentity(ContractModel):
    """Execution identity required to compare a visual state deterministically."""

    application_id: str = Field(min_length=1, max_length=120)
    deployment_id: str = Field(min_length=1, max_length=120)
    route: str = Field(min_length=1, max_length=500)
    state_key: str = Field(min_length=1, max_length=160)
    profile_id: str = Field(min_length=1, max_length=40)
    browser: Literal["chromium", "firefox", "webkit"]
    browser_version: str = Field(min_length=1, max_length=64)
    viewport: dict[str, int]
    device_preset: str | None = Field(default=None, max_length=80)
    locale: str = Field(default="en-US", min_length=2, max_length=40)
    timezone: str = Field(default="UTC", min_length=1, max_length=80)
    color_scheme: Literal["light", "dark", "no-preference"] = "light"
    animations: Literal["disabled", "allowed"] = "disabled"
    full_page: bool = False

    @field_validator("route")
    @classmethod
    def validate_route(cls, value: str) -> str:
        if not value.startswith("/") or "?" in value or "#" in value:
            raise ValueError("route must be an absolute path without query or fragment")
        return value

    @field_validator("viewport")
    @classmethod
    def validate_visual_viewport(cls, value: dict[str, int]) -> dict[str, int]:
        if set(value) != {"width", "height"}:
            raise ValueError("viewport must contain exactly width and height")
        if not 320 <= value["width"] <= 3840 or not 240 <= value["height"] <= 2160:
            raise ValueError("viewport dimensions are outside supported bounds")
        return value


class VisualBaselineCreateRequest(ContractModel):
    identity: VisualBaselineIdentity
    screenshot_png_base64: str = Field(min_length=32, max_length=14_000_000)


class VisualCompareRequest(VisualBaselineCreateRequest):
    threshold: float = Field(default=0.001, ge=0.0, le=0.25)


class VisualInspectionRequest(ContractModel):
    identity: VisualBaselineIdentity
    surface: Literal["canvas", "video", "cross_origin_frame"]
    screenshot_png_base64: str = Field(min_length=32, max_length=2_800_000)
    expected_behavior: str = Field(default="", max_length=500)


class VisualHypothesis(ContractModel):
    """Model interpretation of pixels. It is never a confirmed finding."""

    id: str = Field(min_length=1, max_length=40)
    status: Literal["hypothesis"] = "hypothesis"
    identity_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    surface: Literal["canvas", "video", "cross_origin_frame"]
    provider: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=160)
    tokens_used: int | None = Field(default=None, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    observation: str = Field(min_length=1, max_length=1000)
    confidence: float = Field(ge=0.0, le=1.0)
    supporting_observations: list[str] = Field(default_factory=list, max_length=8)
    contradicting_observations: list[str] = Field(default_factory=list, max_length=8)


class CreateRunRequest(ContractModel):
    url: HttpUrl
    spec: str = Field(min_length=1)
    application_id: str | None = None
    scan_mode: Literal["full", "incremental"] = "full"
    profiles: list[RunProfile] = Field(default_factory=list, max_length=4)
    auth_roles: list[AuthRole] = Field(default_factory=list, max_length=4)
    fault_profiles: list[Literal["offline", "3g", "race"]] = Field(default_factory=list, max_length=3)
    fault_disposable_state: bool = False
    source_map_manifest: SourceMapManifest | None = None

    @model_validator(mode="after")
    def validate_profiles(self) -> CreateRunRequest:
        ids = [profile.id for profile in self.profiles]
        if len(ids) != len(set(ids)):
            raise ValueError("run profile IDs must be unique")
        role_ids = [role.id for role in self.auth_roles]
        if len(role_ids) != len(set(role_ids)):
            raise ValueError("authentication role IDs must be unique")
        if len(self.fault_profiles) != len(set(self.fault_profiles)):
            raise ValueError("fault profile IDs must be unique")
        if "race" in self.fault_profiles and not self.fault_disposable_state:
            raise ValueError("race campaigns require explicit confirmation of disposable test state")
        if self.fault_disposable_state and "race" not in self.fault_profiles:
            raise ValueError("disposable-state confirmation only applies to race campaigns")
        if self.profiles and self.auth_roles:
            raise ValueError("browser profiles and authentication roles cannot be combined in one run")
        if (self.profiles or self.auth_roles) and self.scan_mode == "incremental":
            raise ValueError("profiles and authentication roles require a full scan until baselines are identity-specific")
        return self


class CreateApplicationRequest(ContractModel):
    name: str = Field(min_length=1, max_length=120)
    url: HttpUrl
    environment: str = Field(default="staging", min_length=1, max_length=80)
    spec: str = Field(min_length=1)
    critical_paths: list[str] = Field(default_factory=list)


class UpdateApplicationRequest(ContractModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    url: HttpUrl | None = None
    environment: str | None = Field(default=None, min_length=1, max_length=80)
    spec: str | None = Field(default=None, min_length=1)
    critical_paths: list[str] | None = None


class DeploymentCreateRequest(ContractModel):
    deployment_key: str = Field(min_length=1, max_length=160)
    target_url: HttpUrl
    environment: str = Field(default="staging", min_length=1, max_length=80)
    source_revision: str | None = Field(default=None, max_length=160)


class DeploymentWebhookRequest(DeploymentCreateRequest):
    application_id: str = Field(min_length=1, max_length=160)


class DeploymentSummary(ContractModel):
    id: str = Field(min_length=1)
    application_id: str = Field(min_length=1)
    deployment_key: str
    target_url: HttpUrl
    environment: str
    source_revision: str | None = None
    created_at: datetime


class ScheduleCreateRequest(ContractModel):
    application_id: str = Field(min_length=1)
    interval_seconds: int = Field(ge=60, le=2_592_000)
    timezone: str = Field(default="UTC", min_length=1, max_length=80)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone must be a valid IANA time zone") from exc
        return value


class ScheduleUpdateRequest(ContractModel):
    interval_seconds: int | None = Field(default=None, ge=60, le=2_592_000)
    timezone: str | None = Field(default=None, min_length=1, max_length=80)
    enabled: bool | None = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except ZoneInfoNotFoundError as exc:
                raise ValueError("timezone must be a valid IANA time zone") from exc
        return value

    @model_validator(mode="after")
    def require_change(self) -> ScheduleUpdateRequest:
        if self.interval_seconds is None and self.timezone is None and self.enabled is None:
            raise ValueError("At least one schedule field must be provided")
        return self


class ScheduleSummary(ContractModel):
    id: str = Field(min_length=1)
    application_id: str
    interval_seconds: int = Field(ge=60, le=2_592_000)
    timezone: str
    enabled: bool
    next_run_at: datetime
    created_at: datetime


class VerifyBugRequest(ContractModel):
    deployment_id: str = Field(min_length=1)
    run_id: str | None = None
    timeout_seconds: int = Field(default=120, ge=10, le=600)


class BugVerificationSummary(ContractModel):
    id: str = Field(min_length=1)
    bug_id: str
    deployment_id: str | None = None
    run_id: str | None = None
    status: Literal["RUNNING", "PASS", "FAIL", "ERROR"]
    repro_path: str | None = None
    output_tail: str = ""
    started_at: datetime
    finished_at: datetime | None = None


class ApplicationSummary(ContractModel):
    id: str = Field(min_length=1)
    name: str
    url: HttpUrl
    environment: str
    spec: str
    critical_paths: list[str] = Field(default_factory=list)
    revision: int = Field(default=1, ge=1)
    current_deployment_id: str | None = None
    created_at: datetime
    updated_at: datetime
    last_run_at: datetime | None = None
    run_count: int = Field(default=0, ge=0)
    open_bug_count: int = Field(default=0, ge=0)


class RunMetrics(ContractModel):
    journeys: int = Field(default=0, ge=0)
    passed: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    raw_findings: int = Field(default=0, ge=0)


class RunSummary(ContractModel):
    run_id: str = Field(min_length=1)
    artifact_dir: str = Field(min_length=1)
    target_url: HttpUrl
    spec: str
    accessibility_snapshot: str = ""
    parsed_spec: Spec | None = None
    discovered_elements: list[ElementCatalogEntry] = Field(default_factory=list)
    test_cases: list[TestCase] = Field(default_factory=list)
    test_results: list[TestResult] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    metrics: RunMetrics = Field(default_factory=RunMetrics)
