import type { SelectionAnalysis } from "@/lib/selection-analysis";

function humanize(value: string): string {
  return value.replaceAll("_", " ");
}

export function SelectionSummary({ analysis }: { analysis: SelectionAnalysis | null }) {
  if (!analysis) return null;
  const changes = analysis.surface_changes;
  return (
    <section className="panel selection-summary" aria-label="Test selection analysis">
      <header className="panel-head"><h2>Test selection</h2><small>{humanize(analysis.requested_mode)} requested · {humanize(analysis.execution_mode)} executed</small></header>
      <p>{analysis.selected_count} checks selected · {analysis.skipped_count} skipped</p>
      {analysis.fallback_reasons.length > 0 && <div className="notice"><strong>Full-scan fallback</strong><ul>{analysis.fallback_reasons.map((reason) => <li key={reason}>{humanize(reason)}</li>)}</ul></div>}
      <div className="selection-surfaces">
        {(["new", "changed", "unchanged", "unknown"] as const).map((kind) => (changes[kind]?.length ?? 0) > 0 && <div key={kind}><strong>{humanize(kind)} surfaces</strong><ul>{changes[kind]?.map((surface) => <li key={surface}><code>{surface}</code></li>)}</ul></div>)}
      </div>
      {analysis.test_selection.length > 0 && <details><summary>Selection reasons by test</summary><ul>{analysis.test_selection.map((item) => <li key={item.test_id}><code>{item.test_id}</code> · {humanize(item.reason)}</li>)}</ul></details>}
    </section>
  );
}
