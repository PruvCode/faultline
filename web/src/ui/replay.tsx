import { useState } from "react";
import { Link } from "react-router";
import { duration, plural, shortId } from "../lib/format";
import type { ReplayRun } from "../lib/types";
import { JsonView } from "./JsonView";
import { KindIcon } from "./kinds";
import { Button, buttonClass, Facts, Notice, VerdictMark } from "./primitives";

const GUARANTEE: Record<ReplayRun["guarantee"], string> = {
  recorded: "Nothing was executed. This is the recording itself.",
  reproducible_orchestration: "The agent's own code ran again; tools and models answered from the recording.",
  controlled: "Only the chosen changes differ from the recording.",
  stochastic: "Live calls were made, so another run may give another result.",
};
const COMPARE: Record<ReplayRun["comparability"], string> = {
  comparable: "The result can be compared with the original.",
  degraded: "The result can be compared, with the cautions below.",
  incomparable: "The result says nothing reliable about the original. Do not draw conclusions from it.",
};
const HOW: Record<ReplayRun["matches"][number]["how"], string> = {
  exact: "Same request, recorded answer", canonical: "Equivalent request, recorded answer", override: "Your answer", live: "Live call",
  unmatched: "No recorded answer", blocked: "Blocked, has side effects",
};

export function ReplayResult({ run }: { run: ReplayRun }) {
  const [all, setAll] = useState(false);
  const odd = run.matches.filter((m) => m.how !== "exact");
  const shown = all ? run.matches.slice(0, 500) : odd.slice(0, 20);
  const bad = run.status === "invalid" || run.comparability === "incomparable";
  return (
    <div data-testid="replay-result" className="space-y-5">
      {(bad || run.error) && (
        <Notice tone={bad ? "warn" : "bad"} title={run.status === "invalid" ? "This replay is not valid" : bad ? "This replay cannot be compared" : run.status === "limit_exceeded" ? "The replay hit a limit" : "The agent raised an error"}>
          {run.error}
        </Notice>
      )}
      <Facts items={[
        ["Status", <VerdictMark key="s" value={run.status} />],
        ["Comparability", <span key="c"><VerdictMark value={run.comparability} /> <span className="text-ink-2">{COMPARE[run.comparability]}</span></span>],
        ["What this shows", GUARANTEE[run.guarantee]],
        ["Took", duration(run.duration_ms)],
      ]} />
      {run.reasons.length > 0 && <div className="text-sm"><h3 className="mb-1 font-semibold">Reasons</h3><ul className="list-disc space-y-0.5 pl-4 text-ink-2 [overflow-wrap:anywhere]">{run.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul></div>}
      <div className="flex flex-wrap gap-2">
        {run.result_trace_id && <Link className={buttonClass()} to={`/traces/${run.result_trace_id}`}>Open the replayed run</Link>}
        {run.result_trace_id && !bad && <Link className={buttonClass()} to={`/compare/${run.source_trace_id}/${run.result_trace_id}`}>Compare with the original</Link>}
      </div>
      {Object.keys(run.changes).length > 0 && <JsonView label="Changes" value={run.changes} />}
      {run.matches.length > 0 && (
        <div className="text-sm">
          <h3 className="mb-1 font-semibold">Calls</h3>
          <p className="text-ink-2">{plural(run.matches.length - odd.length, "call")} matched the recording exactly{odd.length > 0 && `, ${odd.length} did not`}.{run.unused_fixtures.length > 0 && ` ${plural(run.unused_fixtures.length, "recorded answer")} went unused.`}</p>
          {shown.length > 0 && (
            <ul className="mt-2 divide-y divide-line border-y border-line">
              {shown.map((m, i) => (
                <li key={i} className="flex flex-wrap items-center gap-x-3 gap-y-0.5 py-1.5">
                  <KindIcon kind={m.kind} /><span className="mono">{m.name}</span><span className="text-ink-3">{shortId(m.span_id)}</span>
                  <span className="ml-auto"><VerdictMark value={m.how} /></span>
                  <span className="basis-full pl-6 text-ink-2">{HOW[m.how]}{m.note && `. ${m.note}`}</span>
                </li>
              ))}
            </ul>
          )}
          {run.matches.length > shown.length && <Button className="mt-2" onClick={() => setAll(true)}>Show all calls</Button>}
        </div>
      )}
    </div>
  );
}
