import type { RunEvent } from "@/lib/generated/contracts";

export interface SelectionAnalysis {
  requested_mode: string;
  execution_mode: string;
  fallback_reasons: string[];
  selected_count: number;
  skipped_count: number;
  surface_changes: { new?: string[]; changed?: string[]; unchanged?: string[]; unknown?: string[] };
  test_selection: { test_id: string; selected: boolean; reason: string }[];
}

/** Return the latest valid selection summary without trusting arbitrary event payload shapes. */
export function latestSelectionAnalysis(events: RunEvent[]): SelectionAnalysis | null {
  const event = [...events].reverse().find((item) => item.type === "selection_update");
  const payload = event?.payload;
  if (!payload || typeof payload.requested_mode !== "string" || typeof payload.execution_mode !== "string") return null;
  const changes = payload.surface_changes;
  const testSelection = payload.test_selection;
  return {
    requested_mode: payload.requested_mode,
    execution_mode: payload.execution_mode,
    fallback_reasons: Array.isArray(payload.fallback_reasons) ? payload.fallback_reasons.filter((item): item is string => typeof item === "string") : [],
    selected_count: typeof payload.selected_count === "number" ? payload.selected_count : 0,
    skipped_count: typeof payload.skipped_count === "number" ? payload.skipped_count : 0,
    surface_changes: changes && typeof changes === "object" ? changes as SelectionAnalysis["surface_changes"] : {},
    test_selection: Array.isArray(testSelection) ? testSelection.filter((item): item is SelectionAnalysis["test_selection"][number] =>
      Boolean(item) && typeof item === "object" && "test_id" in item && typeof item.test_id === "string" &&
      "selected" in item && typeof item.selected === "boolean" && "reason" in item && typeof item.reason === "string") : [],
  };
}
