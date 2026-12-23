import { Link } from "react-router";
import { preview } from "../lib/format";
import type { EvaluationResult } from "../lib/types";
import { VerdictMark } from "./primitives";

export function RuleResults({ e }: { e: EvaluationResult }) {
  if (!e.results.length) return <p className="text-sm text-ink-3">No rules were checked.</p>;
  return (
    <table className="table text-sm">
      <thead><tr><th scope="col">Rule</th><th scope="col">Result</th><th scope="col" className="hidden md:table-cell">Expected</th><th scope="col" className="hidden md:table-cell">Measured</th></tr></thead>
      <tbody>
        {e.results.map((r, i) => (
          <tr key={i}>
            <td className="[overflow-wrap:anywhere]">
              <span className="mono font-bold">{r.rule}</span>
              {r.message && <span className="block text-ink-2">{r.message}</span>}
              {r.span_ids[0] && <Link className="link text-xs text-ink-2" to={`/traces/${e.trace_id}?span=${r.span_ids[0]}`}>Open the step</Link>}
            </td>
            <td>{r.status === "unknown" ? <span title="The trace lacks the data needed to decide"><VerdictMark value="unknown" /></span> : <VerdictMark value={r.status} />}</td>
            <td className="mono hidden max-w-64 text-xs text-ink-2 [overflow-wrap:anywhere] md:table-cell">{preview(r.expected, 200)}</td>
            <td className="mono hidden max-w-64 text-xs text-ink-2 [overflow-wrap:anywhere] md:table-cell">{preview(r.measured, 200)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
