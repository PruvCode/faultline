import { Link } from "react-router";
import { ago, shortId, whenFull } from "../lib/format";
import type { ExperimentRow, ReportRow } from "../lib/types";
import { VerdictMark } from "./primitives";

export function ReportTable({ items }: { items: ReportRow[] }) {
  return (
    <table className="table">
      <thead>
        <tr>
          <th scope="col">Report</th>
          <th scope="col">Verdict</th>
          <th scope="col" className="hidden md:table-cell">Runs</th>
          <th scope="col" className="!pr-0 text-right">Saved</th>
        </tr>
      </thead>
      <tbody>
        {items.map((r) => (
          <tr key={r.id} className="relative">
            <td className="max-w-0" style={{ width: "50%" }}>
              <Link data-nav-item to={`/reports/${encodeURIComponent(r.id)}`} className="block truncate font-medium outline-none after:absolute after:inset-0">{r.title || "Untitled"}</Link>
            </td>
            <td><VerdictMark value={r.verdict} /></td>
            <td className="mono hidden text-ink-3 md:table-cell">
              {r.baseline_id ? shortId(r.baseline_id) : "none"} vs {r.candidate_id ? shortId(r.candidate_id) : "none"}
            </td>
            <td className="whitespace-nowrap !pr-0 text-right text-ink-2" title={whenFull(r.created_at)}>{ago(r.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function ExperimentTable({ items }: { items: ExperimentRow[] }) {
  return (
    <table className="table">
      <thead>
        <tr>
          <th scope="col">Experiment</th>
          <th scope="col">Status</th>
          <th scope="col" className="hidden md:table-cell">Variants</th>
          <th scope="col" className="hidden text-right sm:table-cell">Tasks</th>
          <th scope="col" className="hidden text-right sm:table-cell">Trials</th>
          <th scope="col" className="!pr-0 text-right">Created</th>
        </tr>
      </thead>
      <tbody>
        {items.map((x) => (
          <tr key={x.id} className="relative">
            <td className="max-w-0" style={{ width: "38%" }}>
              <Link data-nav-item to={`/experiments/${encodeURIComponent(x.id)}`} className="block truncate font-medium outline-none after:absolute after:inset-0">{x.name}</Link>
            </td>
            <td><VerdictMark value={x.status} /></td>
            <td className="hidden text-ink-2 md:table-cell">{x.variants.join(", ")}</td>
            <td className="num hidden text-right sm:table-cell">{x.tasks}</td>
            <td className="num hidden text-right sm:table-cell">{x.trials}</td>
            <td className="whitespace-nowrap !pr-0 text-right text-ink-2" title={whenFull(x.created_at)}>{ago(x.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
