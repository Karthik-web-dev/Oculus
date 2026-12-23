import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { fileURLToPath } from "node:url";

test("browser API defaults to the same-origin proxy without a bundled bearer token", () => {
  const source = readFileSync(fileURLToPath(new URL("./api.ts", import.meta.url)), "utf8");
  assert.match(source, /VITE_OCULUS_API_URL \|\| "\/api"/);
  assert.match(source, /X-Oculus-Session/);
  assert.doesNotMatch(source, /VITE_OCULUS_API_TOKEN|Authorization/);
});

test("schedule updates use an encoded schedule path and PATCH method", () => {
  const source = readFileSync(fileURLToPath(new URL("./api.ts", import.meta.url)), "utf8");
  assert.match(source, /export function updateSchedule\(scheduleId: string, changes: ScheduleUpdateRequest\)/);
  assert.match(source, /`\/schedules\/\$\{encodeURIComponent\(scheduleId\)\}`/);
  assert.match(source, /method: "PATCH"/);
  assert.match(source, /body: JSON\.stringify\(changes\)/);
});

test("Jira status renders server-owned issue mapping without credential inputs", () => {
  const source = readFileSync(fileURLToPath(new URL("../components/dashboard/jira-integration-status.tsx", import.meta.url)), "utf8");
  assert.match(source, /apiFetch\("\/integrations\/jira"\)/);
  assert.match(source, /mapping\.browse_url/);
  assert.doesNotMatch(source, /OCULUS_JIRA_API_TOKEN|password|token input/i);
});

test("integration delivery controls retry failed jobs through the authenticated API helper", () => {
  const retry = readFileSync(fileURLToPath(new URL("../components/dashboard/outbox-retries.tsx", import.meta.url)), "utf8");
  const linear = readFileSync(fileURLToPath(new URL("../components/dashboard/linear-integration-status.tsx", import.meta.url)), "utf8");
  const applications = readFileSync(fileURLToPath(new URL("../components/dashboard/applications-screen.tsx", import.meta.url)), "utf8");
  assert.match(retry, /item\.status === "failed"/);
  assert.match(retry, /\/integrations\/\$\{provider\}\/outbox\/\$\{encodeURIComponent\(id\)\}\/retry/);
  assert.match(retry, /disabled=\{Boolean\(busy\)\}/);
  assert.match(retry, /role="status"/);
  assert.match(linear, /apiFetch\("\/integrations\/linear"\)/);
  assert.match(applications, /<LinearIntegrationStatus \/>/);
});

test("run comparison encodes application and run identifiers", () => {
  const source = readFileSync(fileURLToPath(new URL("./api.ts", import.meta.url)), "utf8");
  assert.match(source, /compareApplicationRuns\(/);
  assert.match(source, /encodeURIComponent\(applicationId\)/);
  assert.match(source, /full_run_id: fullRunId, incremental_run_id: incrementalRunId/);
  assert.match(source, /validated_case_savings_fraction/);
  const panel = readFileSync(fileURLToPath(new URL("../components/dashboard/run-comparison-panel.tsx", import.meta.url)), "utf8");
  assert.match(panel, /savings claim not supported/);
  assert.match(panel, /Unknown surfaces/);
  assert.match(panel, /Unavailable:/);
  assert.match(panel, /unknown because complete finding evidence is unavailable/);
  assert.match(panel, /Partial or budget-limited run/);
  assert.match(panel, /Load older runs/);
  assert.match(panel, /Run completeness is unknown/);
});
